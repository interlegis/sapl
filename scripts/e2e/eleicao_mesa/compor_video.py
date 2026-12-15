"""
Junta os quatro vídeos do roteiro (Mesa, telão e os tablets da Ana e do
Bruno) numa grade 2x2 em 1920x1080, sincronizados pelo instante em que cada
página foi aberta, com o nome de cada tela e as legendas do roteiro
(capítulo e passo) numa faixa embaixo.

Precisa do ffmpeg do pacote imageio-ffmpeg (tem xstack, drawtext, libass e
libx264) e das fontes DejaVu:

    python compor_video.py /e2e/video/raw /e2e/video/eleicao-mesa.mp4
"""
import json
import subprocess
import sys

import imageio_ffmpeg

RAW = sys.argv[1] if len(sys.argv) > 1 else '/e2e/video/raw'
SAIDA = sys.argv[2] if len(sys.argv) > 2 else '/e2e/video/eleicao-mesa.mp4'
FONTES = '/usr/share/fonts/truetype/dejavu'
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

TELAS = [('mesa', 'MESA (operador)'), ('telao', 'TELÃO'),
         ('ana', 'TABLET da vereadora Ana Souza'),
         ('bruno', 'TABLET do vereador Bruno Lima')]
# 1280x667 reduzido: a grade ocupa 1842x960 e sobram 120 px para legendas.
W, H = 921, 480

ESTILOS = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, \
OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, \
ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, \
MarginR, MarginV, Encoding
Style: Capitulo,DejaVu Sans,27,&H00FFD27F,&H000000FF,&H00000000,&H00000000,\
-1,0,0,0,100,100,0,0,1,0,0,7,48,48,966,1
Style: Passo,DejaVu Sans,28,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,\
0,0,0,0,100,100,0,0,1,0,0,7,48,48,1003,1
Style: Erro,DejaVu Sans,28,&H004040FF,&H000000FF,&H00000000,&H00000000,\
-1,0,0,0,100,100,0,0,1,0,0,7,48,48,1003,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, \
Text
"""


def tempo_ass(t):
    h, resto = divmod(max(t, 0), 3600)
    m, s = divmod(resto, 60)
    return '%d:%02d:%05.2f' % (h, m, s)


def texto_ass(texto):
    return texto.replace('\\', '\\\\').replace('{', '(').replace('}', ')')


def eventos(legendas):
    fim = legendas[-1]['t'] + 4
    capitulos = [leg for leg in legendas if leg['tipo'] == 'capitulo']
    marcos = sorted(leg['t'] for leg in legendas)
    for i, c in enumerate(capitulos):
        ate = capitulos[i + 1]['t'] if i + 1 < len(capitulos) else fim
        yield 'Capitulo', c['t'], ate, c['texto']
    for p in legendas:
        if p['tipo'] == 'capitulo':
            continue
        ate = next((t for t in marcos if t > p['t']), fim)
        if p['tipo'] == 'erro':
            yield 'Erro', p['t'], ate, 'FALHA DO ROTEIRO: ' + p['texto']
        else:
            yield 'Passo', p['t'], ate, p['texto']


def main():
    roteiro = json.load(open('%s/roteiro.json' % RAW))
    legendas_ass = '%s/legendas.ass' % RAW
    with open(legendas_ass, 'w') as f:
        f.write(ESTILOS)
        for estilo, inicio, fim, texto in eventos(roteiro['legendas']):
            f.write('Dialogue: 0,%s,%s,%s,,0,0,0,,%s\n' % (
                tempo_ass(inicio), tempo_ass(fim), estilo, texto_ass(texto)))

    entradas, filtros = [], []
    for i, (tela, rotulo) in enumerate(TELAS):
        entradas += ['-i', roteiro['videos'][tela]]
        # O vídeo de cada tela começa quando a página abriu; as legendas
        # contam a partir da última tela aberta.
        corte = max(0.0, -roteiro['inicios'][tela])
        filtros.append(
            '[%d:v]trim=start=%.3f,setpts=PTS-STARTPTS,fps=25,'
            'scale=%d:%d,setsar=1,'
            "drawtext=fontfile=%s/DejaVuSans-Bold.ttf:text='%s':x=10:y=10:"
            'fontsize=22:fontcolor=white:box=1:boxcolor=0x1f3a93@0.85:'
            'boxborderw=7[v%d]' % (i, corte, W, H, FONTES,
                                   rotulo.replace(':', '\\:'), i))
    filtros.append('[v0][v1][v2][v3]xstack=inputs=4:'
                   'layout=0_0|w0_0|0_h0|w0_h0:shortest=1[g]')
    filtros.append('[g]pad=1920:1080:39:0:black,subtitles=%s:fontsdir=%s'
                   '[out]' % (legendas_ass, FONTES))
    subprocess.run([
        FFMPEG, '-y', '-hide_banner', '-loglevel', 'error', *entradas,
        '-filter_complex', ';'.join(filtros), '-map', '[out]',
        '-c:v', 'libx264', '-preset', 'medium', '-crf', '22',
        '-pix_fmt', 'yuv420p', '-movflags', '+faststart', SAIDA],
        check=True)

    with open(SAIDA.rsplit('.', 1)[0] + '-capitulos.txt', 'w') as f:
        for c in roteiro['legendas']:
            if c['tipo'] == 'capitulo':
                m, s = divmod(int(c['t']), 60)
                f.write('%02d:%02d  %s\n' % (m, s, c['texto']))
    print('ok', SAIDA)


if __name__ == '__main__':
    main()
