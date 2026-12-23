<template>
        <div class="painel p-3 d-flex flex-column" id="obs_materia_div" v-if="mostraMateria">
            <div class="flex-grow-1">
                <h2 id="mat_em_votacao" class="text-subtitle text-center mb-3 pb-1">
                    {{ tituloMateria }}
                </h2>
                <template v-if="materia.texto">
                    <span id="materia_legislativa_texto"
                          class="fs-4 text-white d-block mb-1">{{ materia.texto }}</span>
                    <span id="materia_legislativa_ementa"
                          class="fs-6 fst-italic opacity-75 text-white">{{ materia.ementa }}</span>
                </template>
                <span v-else id="materia_legislativa_texto" class="fs-4 text-white d-block mb-1">
                    Não há nenhuma matéria votada ou para votação.
                </span>

                <div class="mt-2 text-warning" style="font-size: 0.9rem">
                    <span id="observacao_materia">{{ observacaoCurta }}</span>
                </div>

                <div id="resultado_votacao"
                     :class="['text-title', 'mt-auto', 'text-center', 'd-block', 'fs-2', classeResultado]">
                    {{ materia.resultado_votacao }}
                </div>
            </div>
        </div>
</template>

<script>
import { mapState } from 'pinia';
import { usePainelStore } from '@/__apps/painel/store/painelStore';
export default {
  name: 'PainelMateria',
  data() {
    return {
    };
  },
  mounted() {
    console.log('PainelMateria mounted');
  },
  beforeDestroy() {},
  computed: {
    ...mapState(usePainelStore, ["mostraMateria", "materia", "tituloMateria",
                                 "classeResultado", "observacaoCurta"])
  }
};
</script>

<style scoped>
.text-title {
  color: var(--text-highlight);
  letter-spacing: 1px;
}

.resultado-aprovado {
  color: #7CFC00;
}

.resultado-rejeitado {
  color: red;
}
</style>