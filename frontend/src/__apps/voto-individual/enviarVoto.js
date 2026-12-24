// Envio do voto pela API do voto individual (docs/api-voto-individual.md).
//
// Cada toque gera um request_id; as novas tentativas do mesmo toque
// repetem o mesmo id, e o servidor devolve o recibo original em vez de
// gravar de novo. Sem resposta (rede caiu, tempo esgotado), o tablet
// pergunta pelo request_id se o voto foi gravado antes de tentar outra vez.
// seq cresce a cada toque na mesma rodada: um pedido antigo que chegue
// atrasado não sobrescreve o mais novo.

const TENTATIVAS = 3
const ESPERA_MS = 1000
const TEMPO_LIMITE_MS = 8000

function novoId () {
  if (window.crypto && window.crypto.randomUUID) return window.crypto.randomUUID()
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
    const r = Math.random() * 16 | 0
    return (c === 'x' ? r : (r & 0x3 | 0x8)).toString(16)
  })
}

function proximoSeq (rodadaId) {
  const chave = `sapl-voto-seq-${rodadaId}`
  let seq = 0
  try {
    seq = (parseInt(window.localStorage.getItem(chave), 10) || 0) + 1
    window.localStorage.setItem(chave, String(seq))
  } catch (e) {
    seq = Date.now() % 1000000000
  }
  return seq
}

function comTempoLimite (promessa) {
  return Promise.race([
    promessa,
    new Promise((resolve, reject) => setTimeout(
      () => reject(new TypeError('tempo esgotado')), TEMPO_LIMITE_MS))
  ])
}

function esperar (ms) {
  return new Promise(resolve => setTimeout(resolve, ms))
}

class ErroVoto extends Error {
  constructor (message, codigo, status) {
    super(message)
    this.codigo = codigo
    this.status = status
  }
}

async function confirmar (url, rodadaId, requestId) {
  const params = new URLSearchParams({ rodada_id: rodadaId, request_id: requestId })
  const resp = await comTempoLimite(fetch(`${url}?${params}`, { credentials: 'same-origin' }))
  return resp.status === 200 ? resp.json() : null
}

export async function enviarVoto ({ url, csrfToken, rodadaId, voto }) {
  const pedido = {
    rodada_id: rodadaId,
    voto,
    request_id: novoId(),
    seq: proximoSeq(rodadaId)
  }
  for (let tentativa = 1; ; tentativa++) {
    let resp
    try {
      resp = await comTempoLimite(fetch(url, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
        body: JSON.stringify(pedido)
      }))
    } catch (e) {
      // Sem resposta: o voto pode ter sido gravado. Confere antes de reenviar.
      const recibo = await confirmar(url, rodadaId, pedido.request_id).catch(() => null)
      if (recibo) return recibo
      if (tentativa >= TENTATIVAS) {
        throw new ErroVoto('Sem conexão com o servidor. Confira o voto antes de votar de novo.', 'sem_conexao', 0)
      }
      await esperar(ESPERA_MS * tentativa)
      continue
    }
    if (resp.status === 200 || resp.status === 201) return resp.json()
    const corpo = await resp.json().catch(() => ({}))
    if (resp.status === 429) {
      const espera = parseInt(resp.headers.get('Retry-After'), 10) || 5
      throw new ErroVoto(`Muitos pedidos. Aguarde ${espera} s e tente de novo.`, 'limite', 429)
    }
    if (resp.status >= 500 && tentativa < TENTATIVAS) {
      await esperar(ESPERA_MS * tentativa)
      continue
    }
    throw new ErroVoto(corpo.mensagem || corpo.detail || 'Não foi possível registrar o voto.',
      corpo.codigo || '', resp.status)
  }
}
