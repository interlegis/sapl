<template>
    <div class="painel position-relative bottom-0 hora-brasao">
        <div class="row justify-content-center align-items-center">
            <div class="col-4 text-center" id="logo-container" v-if="brasao">
                <img :src="brasao" id="logo-painel" class="logo-painel" alt="Brasão" />
            </div>
            <div :class="['text-center', brasao ? 'col-4' : 'col-12 mt-5']" id="relogio-container">
                <span class="fs-1 fw-bold" id="relogio">{{ relogio }}</span>
            </div>
        </div>
    </div>
</template>

<script>
import { mapState } from 'pinia';
import { agoraServidorMs, usePainelStore } from '@/__apps/painel/store/painelStore';
export default {
  name: 'PainelFooter',
  props: {
  },

  data() {
    return {
      data_atual: "",
      relogio: "",
      currentDateTimeId: null,
    }
  },

  methods: {
    // Hora e fuso do servidor (P-10): o PC do telão pode estar adiantado
    // ou atrasado, e a Casa pode não estar em UTC-3.
    agora() {
      const store = usePainelStore();
      const offset = store.utc_offset_min !== null ? store.utc_offset_min : -180;
      return moment.utc(agoraServidorMs(store)).utcOffset(offset);
    },
    startCurrentDateTime() {
         this.data_atual = this.agora().format("DD/MM/YY");
         this.currentDateTimeId = setInterval(() => {
            this.relogio = this.agora().format("HH:mm:ss");
         }, 500);
    },
  },
  beforeDestroy() {
      if (this.currentDateTimeId) {
        clearInterval(this.currentDateTimeId);
        console.log('currentDateTimeId Interval cleared.');
      }
  },
  computed: {
    ...mapState(usePainelStore, {
      brasao: (store) => (store.sessao && store.sessao.brasao) || '',
    })
  },
  mounted() {
    console.log('PainelFooter component mounted');
    this.startCurrentDateTime();
  }
}
</script>

<style scoped>
.logo-painel {
  max-height: 150px;
  width: auto;
}
.hora-brasao {
  border-top: 1px solid #333;
}
</style>