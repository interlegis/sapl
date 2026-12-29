// frontend/src/__apps/painel/store/painelStore.js
//
// Store Pinia do painel. Substitui o store Vuex inline: um único ponto de
// entrada (`applyData`), alimentado pelo payload normalizado a partir do
// full-snapshot broadcast do backend (sapl/painel/views.py::
// build_dados_painel()) — não há mais eventos incrementais
// (`vote.update`/`stopwatch.update`); qualquer mudança de estado é
// republicada como um novo snapshot completo.

import { defineStore } from 'pinia'
import { DEFAULT_STATE, normalizePainelData } from '../ws/normalizePainel'

// Hora do servidor em ms, a partir do relógio deste PC e da diferença
// estimada pelo store.
export function agoraServidorMs (store) {
  return Date.now() + (store.relogio_offset_ms || 0)
}

function deepClone (x) {
  return JSON.parse(JSON.stringify(x))
}

export const usePainelStore = defineStore('painel', {
  state: () => ({
    ...deepClone(DEFAULT_STATE),
    gerado_em: null,
    // Diferença entre o relógio do servidor e o deste PC, estimada pelo
    // gerado_em de cada snapshot (ver agoraServidorMs). O relógio e o
    // cronômetro do telão usam a hora do servidor, não a do PC (P-10).
    relogio_offset_ms: null,
    utc_offset_min: null
  }),

  getters: {
    canRender: (s) => !!(s.sessao_aberta && s.painel_aberto),

    // Regras do telão do 3.1.x (painel/index.html, P-8):
    // - parlamentares continuam na tela com a sessão finalizada;
    // - matéria e resultado somem na sessão solene e na finalizada;
    // - resultado não aparece para matéria de leitura.
    mostraParlamentares: (s) => !!(s.painel_aberto && s.sessao_iniciada),
    mostraMateria: (s) => !!(s.sessao_aberta && s.painel_aberto && !s.sessao.sessao_solene),
    mostraResultado: (s) => !!(s.sessao_aberta && s.painel_aberto && !s.sessao.sessao_solene &&
      s.materia.tipo_votacao !== 'Leitura'),
    tituloMateria: (s) => {
      const resultado = (s.materia.resultado_votacao || '').toUpperCase()
      if (resultado.includes('APROV') || resultado.includes('REJEIT')) return 'Matéria Votada'
      if (resultado.includes('LIDA')) return 'Matéria Lida'
      return s.materia.tipo_votacao === 'Leitura' ? 'Matéria em Leitura' : 'Matéria em Votação'
    },
    classeResultado: (s) => {
      const resultado = (s.materia.resultado_votacao || '').toUpperCase()
      if (resultado.includes('APROV')) return 'resultado-aprovado'
      if (resultado.includes('REJEIT')) return 'resultado-rejeitado'
      return ''
    },
    observacaoCurta: (s) => {
      const texto = s.materia.observacao || ''
      return texto.length > 151 ? texto.substr(0, 145) + '(...)' : texto
    },

    // Getters usados pelo app `votacao` (apuração ao vivo a partir dos votos).
    totalVotos: (s) => {
      const totals = [
        { tipo: 'Sim', total: 0 },
        { tipo: 'Não', total: 0 },
        { tipo: 'Abstenção', total: 0 },
        { tipo: 'Não Votou', total: 0 }
      ]
      s.parlamentares.forEach((p) => {
        if (p.voto) {
          const entry = totals.find((t) => t.tipo === p.voto)
          if (entry) entry.total++
        }
      })
      return totals
    },
    numPresentes: (s) => s.parlamentares.length,
    totalVotados: (s) =>
      s.parlamentares.filter((p) => p.voto && p.voto !== 'Não Votou').length
  },

  actions: {
    // Aplica o payload completo (`type: "data"`) do WebSocket.
    applyData (raw) {
      // Dois eventos simultâneos (ex.: dois votos de tablet) podem chegar
      // fora de ordem: descarta o snapshot montado antes do que está na tela.
      const geradoEm = raw && typeof raw.gerado_em === 'number' ? raw.gerado_em : null
      if (geradoEm !== null && this.gerado_em !== null && geradoEm < this.gerado_em) {
        return
      }
      if (geradoEm !== null) {
        this.gerado_em = geradoEm
        // O atraso de entrega só diminui a estimativa: fica a maior. Uma
        // diferença de mais de um minuto é o relógio do PC sendo ajustado.
        const estimativa = geradoEm * 1000 - Date.now()
        if (this.relogio_offset_ms === null || estimativa > this.relogio_offset_ms ||
            Math.abs(estimativa - this.relogio_offset_ms) > 60000) {
          this.relogio_offset_ms = estimativa
        }
      }
      if (raw && typeof raw.utc_offset_min === 'number') {
        this.utc_offset_min = raw.utc_offset_min
      }

      const next = normalizePainelData(raw)

      // flags simples
      this.sessao_aberta = next.sessao_aberta
      this.sessao_iniciada = next.sessao_iniciada
      this.sessao_finalizada = next.sessao_finalizada
      this.painel_aberto = next.painel_aberto
      this.mostrar_voto = next.mostrar_voto
      this.message = next.message
      this.cronometro_ativo = next.cronometro_ativo

      // objeto aninhado: patch (preserva reatividade dos campos)
      Object.assign(this.sessao, next.sessao)

      // cronômetros: só start/stop/reset explícitos (ver Cronometro.vue/
      // CronometroList.vue) reagem a mudança de valor — nunca a um toggle
      // por broadcast, que dispara em qualquer voto/matéria aberta, não só
      // em ações de cronômetro.
      this.cronometro_discurso = next.cronometro_discurso
      this.cronometro_aparte = next.cronometro_aparte
      this.cronometro_ordem = next.cronometro_ordem
      this.cronometro_consideracoes = next.cronometro_consideracoes
      this.registro_aberto = next.registro_aberto
      this.item_aberto = next.item_aberto

      // arrays: trocar referência (voto já vem aplicado por parlamentar
      // dentro de next.parlamentares — get_votos() no backend já inlina o
      // voto de cada presente, não há mais um mapa separado a reaplicar)
      this.parlamentares = next.parlamentares
      this.oradores = next.oradores

      // objetos grandes: substituir
      this.materia = next.materia
      this.resultado = next.resultado

      // tipos de resultado (app votacao): nunca vem no broadcast do
      // WebSocket (ver GAP 3 do plano de merge) — só sobrescreve quando o
      // payload realmente traz a lista, preservando o valor populado uma
      // vez a partir do contexto inicial renderizado pelo Django.
      if (next.tipos_resultado && next.tipos_resultado.length) {
        this.tipos_resultado = next.tipos_resultado
      }
    }
  }
})
