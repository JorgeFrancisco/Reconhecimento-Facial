from facerec.vision.camera import times_filter

times_filter()  # pergunta ao ffmpeg só uma vez, antes de os testes trocarem o Popen por um falso
from facerec.suspect_watch import Round

# A conferência das suspeitas roda em outra linha de execução. Nos testes, cada volta do laço faz um passo dela: o resultado não depende do
# tempo, e nada continua gravando depois do fim. test_large_gallery confere a linha de execução de verdade.
in_background = Round.advance
Round.advance = Round.step  # type: ignore[method-assign]
from adapters.homeassistant import language

# Nenhum teste pergunta o idioma ao HA de verdade; quem testa a escolha do idioma troca isto.
language.ha_language = lambda: 'pt-BR'  # type: ignore[assignment]
