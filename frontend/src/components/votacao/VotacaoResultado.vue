<template>
    <div v-if="parlamentares && parlamentares.length > 0">
        <legend>Situação da Votação:</legend>
        <div id="soma_votos">
            <div class="row">
                <div class="col-md-12">Sim: {{ votosSim }}</div>
            </div>
            <div class="row">
                <div class="col-md-12">Não: {{ votosNao }}</div>
            </div>
            <div class="row">
                <div class="col-md-12">Abstenções: {{ votosAbstencao }}</div>
            </div>
            <div class="row">
                <div class="col-md-12">Ainda não votaram: {{ naoVotou }}</div>
            </div>
        </div>
    </div>
</template>

<script>
import { mapState } from 'pinia';
import { usePainelStore } from '@/__apps/painel/store/painelStore';
export default {
  name: 'VotacaoResultado',
  computed: {
    ...mapState(usePainelStore, ['parlamentares', 'totalVotos']),
    votosSim() {
      const entry = this.totalVotos.find(t => t.tipo === 'Sim');
      return entry ? entry.total : 0;
    },
    votosNao() {
      const entry = this.totalVotos.find(t => t.tipo === 'Não');
      return entry ? entry.total : 0;
    },
    votosAbstencao() {
      const entry = this.totalVotos.find(t => t.tipo === 'Abstenção');
      return entry ? entry.total : 0;
    },
    // 'Não Votou' só é gravado no encerramento: durante a votação, conta
    // os presentes ainda sem voto.
    naoVotou() {
      return this.parlamentares.filter(p => !p.voto || p.voto === 'Não Votou').length;
    }
  },
  mounted() {
    console.log('VotacaoResultado mounted');
  }
};
</script>
