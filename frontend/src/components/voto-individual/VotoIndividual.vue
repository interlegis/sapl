<template>
    <div class="container-fluid text-center py-4">
        <template v-if="!errorMessage">
            <h1 class="mb-3">{{ sessaoPlenaria }}</h1>

            <h2 class="mb-3">
                Voto:
                <span :class="votoColorClass">{{ votoParlamentar }}</span>
            </h2>
            <p v-if="statusMessage" class="text-info">{{ statusMessage }}</p>

            <div class="my-4">
                <h3 class="mb-2">Matéria em Votação</h3>
                <div class="fs-4">{{ materia.texto }}</div>
                <div class="fs-6 fst-italic">{{ materia.ementa }}</div>
            </div>

            <!-- O voto vai pela API (/api/sessao/votante/voto/) com a rodada
                 que esta tela mostra: reaberta a votação, o servidor recusa
                 o voto da rodada anterior. -->
            <div class="d-flex justify-content-center gap-3 flex-wrap">
                <button v-for="opcao in opcoes" :key="opcao.voto" type="button"
                        :class="['btn', 'btn-lg', opcao.classe, 'btn-voto']"
                        :disabled="enviando || !rodadaId"
                        @click="votar(opcao.voto)">{{ opcao.voto }}</button>
            </div>
            <p v-if="enviando" class="text-info mt-3">Enviando voto…</p>
            <p v-if="avisoMessage" class="text-warning mt-3">{{ avisoMessage }}</p>
        </template>

        <template v-else>
            <h1 class="my-5">⏸</h1>
            <h2 class="text-warning">{{ errorMessage }}</h2>
        </template>

        <div class="mt-5">
            <button type="button" class="btn btn-lg btn-primary me-2" @click="reload">Atualizar</button>
            <button type="button" class="btn btn-lg btn-secondary" @click="closeWindow">Sair</button>
        </div>
    </div>
</template>

<script>
import { mapState } from 'pinia'
import { usePainelStore } from '@/__apps/painel/store/painelStore'
import { enviarVoto } from '@/__apps/voto-individual/enviarVoto'

export default {
  name: 'VotoIndividual',
  data () {
    return {
      materiaId: '',
      errorMessage: '',
      statusMessage: '',
      votoParlamentar: '',
      rodadaId: '',
      avisoMessage: '',
      enviando: false,
      csrfToken: '',
      opcoes: [
        { voto: 'Sim', classe: 'btn-success' },
        { voto: 'Não', classe: 'btn-danger' },
        { voto: 'Abstenção', classe: 'btn-secondary' }
      ]
    }
  },
  computed: {
    ...mapState(usePainelStore, ['materia', 'sessao']),
    sessaoPlenaria () {
      return this.sessao && this.sessao.sessao_plenaria
    },
    votoColorClass () {
      if (this.votoParlamentar === 'Sim') return 'text-success'
      if (this.votoParlamentar === 'Não') return 'text-danger'
      if (this.votoParlamentar === 'Abstenção') return 'text-white'
      return ''
    }
  },
  mounted () {
    const el = document.getElementById('csrf-token')
    this.csrfToken = el ? el.value : ''
  },
  methods: {
    votar (voto) {
      this.enviando = true
      this.avisoMessage = ''
      enviarVoto({
        url: window.VOTO_INDIVIDUAL_API_URL,
        csrfToken: this.csrfToken,
        rodadaId: this.rodadaId,
        voto
      })
        .then(recibo => {
          this.votoParlamentar = recibo.voto
        })
        .catch(erro => {
          this.avisoMessage = erro.message
        })
        .finally(() => {
          this.enviando = false
          // Pede o estado de novo: o recibo e a mensagem vêm de lá.
          this.$emit('votou')
        })
    },
    reload () {
      document.location.reload()
    },
    closeWindow () {
      window.close()
    }
  }
}
</script>
