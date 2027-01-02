# Changelog

[English](CHANGELOG.md)

## 1.16.4

- **Cabeça abaixada não mantém mais a identidade confirmada:** a tolerância para cima e para baixo passou de 25° para 15°, e, depois de um quadro recusado, são
  necessários dois bons seguidos para renovar o prazo. Antes, um único quadro medido dentro do limite bastava.
- **Ângulo do rosto ao vivo mais preciso:** aparece de grau em grau, na média das últimas medidas, e não mais de 5 em 5.

## 1.16.3

- **Continuar confirmada agora exige estar de frente:** antes, só confirmar exigia, e a cabeça abaixada mantinha a confirmação. Agora o prazo só se renova com um
  quadro que também serviria para confirmar: rosto reto (com tolerância para os lados, para cima e para baixo), a uma distância adequada e com prova de vida aprovada.
- **Tempos menores:** a confirmação termina após 10 s sem um quadro assim (eram 30 s) e 5 s depois de a pessoa sair de vista (eram 10 s).
- **O cartão diz por que está terminando:** por exemplo, "termina em 00:06: rosto virado ou abaixado".

## 1.16.2

- **Menos suspeitas falsas de foto ou tela:** uma única prova de vida ruim já não termina a confirmação. O App passa a conferir todas as imagens e a termina após
  três ruins.
- **Situação mais rápida:** quem está de frente à espera da confirmação é conferido a cada 0,5 s, em vez de 2 s, e a aba Agora se atualiza a cada segundo.
  O aviso de foto ou tela dá lugar ao motivo seguinte após 3 s, em vez de 10 s.
- **Texto mais claro:** o cartão mostra "Identidade confirmada" ou "Identidade não confirmada".

## 1.16.1

- **Confirmação no cartão da pessoa:** na aba Agora, "Confirmado" ou "Não confirmado", com o motivo, agora aparece no cartão de cada pessoa, junto de "Fora de
  vista". Antes, ficava entre as informações do ambiente.
- **Contagem:** quando a confirmação não está sendo renovada, o cartão mostra quanto falta e por quê, por exemplo "Confirmado, termina em
  00:08: fora de vista" ou "sem nova prova de vida" (rosto de lado ou longe).

## 1.16.0

- **Prova de vida inconclusiva:** uma nota que não decide já não termina a confirmação sozinha. Duas seguidas terminam. Uma foto ou tela continua terminando na
  hora, e uma prova inconclusiva nunca confirma ninguém.
- **Por que alguém não está confirmado:** aparece na aba Agora, por exemplo "Não confirmado: Ana (longe da câmera)" ou "(possível foto ou tela)". Somente com
  **Confirmar pessoas** ligado naquele ambiente.
- **O aprendizado não muda:** um rosto com prova inconclusiva continua sem ser aprendido, em todas as câmeras.

## 1.15.5

- **Pessoa confirmada:** a confirmação podia durar para sempre sem outra prova de vida. Se uma imagem da pessoa, de lado, borrada, pequena ou no infravermelho,
  tomasse o lugar dela, ela continuava confirmada. Agora a confirmação termina após 30 s sem outra prova de vida aprovada.
- **Para as automações:** quem fica de lado para a câmera sai do sensor de pessoa confirmada após 30 s e volta ao ficar de frente, então o sensor pode mudar
  mais vezes. O sensor **Quem está** não muda.

## 1.15.4

- **Amostra original:** quando ela era suspensa e, depois, a que ficou no lugar dela também, as duas ficavam marcadas como a original. Agora só a verdadeira
  tem a marca e volta ao primeiro lugar quando restaurada. Nenhuma amostra se perdeu nem foi para outra pessoa.
- **Backup do Home Assistant:** o HA agora desliga o App durante o backup e o liga de novo em seguida, e o reconhecimento para por alguns instantes. Com o App
  ligado, quem fosse cadastrado ou alterado naquele momento podia ficar sem amostras no backup.

## 1.15.3

- **Queda de energia ao restaurar uma cópia (sem o Home Assistant):** se a energia caísse logo depois da restauração, o cadastro podia se perder, junto com a
  cópia do anterior. Agora o cadastro de antes só sai quando o novo está no disco. Encontrado cortando a energia de uma máquina virtual.
- **Fotos e cópias diárias:** também esperam o disco antes de tomar o lugar das anteriores.

## 1.15.2

Correções encontradas em uma bateria de testes de falha (veja "Testes" no README):

- **Histórico estragado:** se só uma parte do `history.db` se estragasse, o App parava de gravar o histórico e de mostrar as mensagens. Agora ele guarda o
  arquivo à parte e recomeça com tudo o que ainda puder ser lido.
- **Arquivo de banco vazio:** se o `app.db` ou o `samples.db` virasse um arquivo vazio, o App abria sem ninguém, mesmo com a cópia de segurança boa. Agora ele usa a cópia.
- **Renomear com o disco cheio:** a mensagem avisa que a mudança ainda não foi gravada, como já fazia ao apagar.
- **App aberto com o disco cheio:** o histórico volta sozinho quando há espaço. Antes, ficava desligado até reiniciar.
- **Banco das amostras estragado e disco cheio na partida:** o App para com uma mensagem clara e mantém a cópia de segurança, usada quando houver espaço.
- **Restaurar uma cópia (sem o Home Assistant):** um arquivo inválido gera uma mensagem clara, e nada é alterado.

## 1.15.1

- **Textos que ficavam em português:** o Juntar amostras, os motivos de rosto rejeitado (Estatísticas) e o nome de um visitante sem nome seguem o idioma escolhido.
- **Redação:** "1 amostra" no lugar de "1 amostras".
- **Câmera sem imagem:** o log diz que a câmera respondeu, mas não enviou nenhuma imagem, no lugar de uma linha técnica do ffmpeg.

## 1.15.0

- **Log do App em inglês:** a partida, os avisos e os erros saem no mesmo idioma das entidades no HA. Antes do aceite do aviso inicial, vale o idioma do HA.
  Em instalações em português nada muda.

## 1.14.1

- **Nome novo:** o App passa a se chamar **Face Recognition** na loja, na lista de Apps e no menu lateral. É o mesmo App: o cadastro, os ajustes, as entidades
  e o endereço do repositório não mudam. A página em português continua com o título Reconhecimento Facial.
- **App sem o Home Assistant:** o log mostra também em inglês o código para criar a senha, e os comentários do `compose.yml` estão em inglês.

## 1.14.0

- **Entidades em inglês em instalações novas:** quem instalar com o Home Assistant em outro idioma recebe nomes, estados e atributos em inglês, como
  `sensor.who_is_in_kitchen`, "Nobody" e `people`. O idioma é definido no aceite do aviso inicial e não muda depois, para não quebrar automações.
- **Sem mudança em quem já usa o App:** as entidades, os estados e os atributos continuam os mesmos, em português.
- **Opções do App em inglês:** os textos citam as abas e os botões com os nomes em inglês.
- **Documentação em inglês:** README, documentação e novidades. As versões em português ficam ao lado, nos arquivos `.pt-BR.md`. O aviso de atualização
  do Home Assistant passa a mostrar as novidades em inglês, porque ele lê um arquivo só.

## 1.13.0

- **Página do App em inglês:** todas as abas, o aviso inicial e a tela de login existem em português e em inglês.
- **Idioma em Ajustes:** Automático, Português ou English. No Automático, a página segue o idioma do Home Assistant; fora dele, o do navegador.
- **Registros antigos também:** o que já está no Histórico aparece no idioma escolhido, sem mudar o que está guardado.
- **Sem mudança no Home Assistant:** os nomes e os estados das entidades, os avisos e o log continuam em português.

## 1.12.7

- **Sobras de formatos antigos apagadas:** os arquivos que as versões anteriores guardavam depois de passar o cadastro, os ajustes e o histórico para
  os bancos são apagados na primeira partida. Um deles ainda tinha os endereços das câmeras, com as senhas. Nada disso era usado pelo App.
- **Conversões futuras:** o arquivo antigo é apagado assim que o banco é conferido. Para voltar a uma versão anterior, restaure um backup do App.
- **Nomes em inglês:** a pasta dos modelos passa de `modelos` para `models`, sem baixar nada de novo, e um arquivo estragado passa a ser guardado com
  `.broken-` no nome, por 30 dias.

## 1.12.6

- **Estatísticas e Histórico rápidos com muitas pessoas:** com 20 mil pessoas e 10 mil passagens por dia, o resumo de hoje levava 56 s e agora leva
  0,2 s. O Histórico levava 0,6 s e agora abre na hora. Os números mostrados são os mesmos.
- **Resumo de 30 dias:** quando alguém é cadastrado ou renomeado, só os dias em que essa pessoa apareceu são calculados de novo.
- **Quadros de pessoas nas Estatísticas:** mostram as 50 primeiras e informam o total. Os de reconhecimento e de amostras passam a vir em ordem, da
  pessoa com mais passagens, ou com mais amostras novas, à com menos.
- **Limpeza dos registros vencidos:** é feita aos poucos. Antes, diminuir Dias guardados podia parar o reconhecimento por alguns segundos.
- O banco do histórico ganha um índice na primeira partida, e a 1.12.5 e as anteriores não abrem mais esse banco.

## 1.12.5

- **Atributos repetidos retirados dos sensores do Home Assistant.** Se uma automação sua usa algum, troque antes de atualizar:
  - Em **Quem está no ambiente**: `reconhecimento_ligado` (use o estado "Desligado" ou o interruptor), `camera_conectada` (use o estado
    "Sem câmera") e `desconhecidos` (os visitantes já aparecem no estado).
  - Em **Pessoa confirmada no ambiente**: `texto` (é o próprio estado).
- Continuam: `pessoas`, `nao_identificado` e `erro` no primeiro, e `confianca`, `pessoas` e `ultima` no segundo.

## 1.12.4

- **Comparação mais rápida:** a partir do terceiro quadro de um rosto, o App convertia as amostras de todas as pessoas a cada comparação. Com 20 mil
  pessoas, isso levava 0,56 s, e agora leva 0,02 s. As regras de reconhecimento são as mesmas.
- **Laço mais leve em cadastros grandes:** os nomes só são reunidos de novo quando o cadastro muda, e não a cada volta e em cada câmera.
- **Primeira cópia de segurança depois de abrir:** é feita em segundo plano, sem parar o reconhecimento.
- **Sensor Quem está no ambiente:** o atributo `pessoas_na_galeria`, com o nome de todos os cadastrados, foi retirado. Com muita gente, cada mudança
  enviava a lista inteira ao Home Assistant. A lista continua na aba Pessoas.

## 1.12.3

- **Partida mais rápida em cadastros grandes:** as fotos não passam mais pelo detector de rostos a cada partida. A nota de cada uma já
  considera o rosto coberto. Com 20 mil fotos, isso levaria quase 8 minutos. O App só confere, aos poucos e já em uso, se cada arquivo está inteiro.
- **Aba "Quem é?":** mostra as 60 pessoas mais parecidas com o visitante. Com mais gente no cadastro, as outras aparecem pela busca por nome ou ID.
- **Menos pausas em cadastros grandes:** gravar uma mudança, apagar alguém, juntar um visitante e atualizar a cópia de segurança tratam só das pessoas
  que mudaram, e o cadastro aberto não é mais revisado pelo coletor de memória do Python.

## 1.12.2

- **Conferência de suspeitas guardada:** o resultado fica em `suspects.db`. Depois de reiniciar, o App só
  confere quem mudou e, se parou no meio, continua de onde estava. O arquivo pode ser apagado: é refeito, e não entra no backup.
- A conferência roda sempre em segundo plano, com pausas, em qualquer tamanho de cadastro.

## 1.12.1

- **Menos memória em cadastros grandes:** a comparação usa as amostras como vieram do banco, sem outra cópia dos números, e os dados de cada uma ocupam
  menos. Com 20 mil pessoas e 200 mil amostras, de 1,2 GB para 740 MB.
- Aba Pessoas: com mais de 60 pessoas, a lista aparece em partes, com o botão "Mostrar mais" e busca por nome ou ID.
- Amostras suspeitas: depois da primeira conferência, só é conferido quem mudou e quem pode ser afetado. Em cadastros com mais de 10 mil
  amostras, a conferência roda em segundo plano, com pausas.
- Segundo modelo: só são revistas as pessoas que mudaram.
- Comparação mais rápida em cadastros grandes: o App sabe quando o cadastro mudou, sem verificar todas as pessoas a cada rosto.
- As regras de reconhecimento e de suspeita são as mesmas.

## 1.12.0

- **Amostras em banco próprio:** os números das amostras passam dos arquivos para o `samples.db`, separado do banco do App. Na primeira partida elas são
  convertidas e conferidas uma a uma, e os arquivos de antes ficam guardados por 30 dias. As regras de reconhecimento são as mesmas.
- **Abertura mais rápida em cadastros grandes:** com 20 mil pessoas e 200 mil amostras, de 42 s para 6 s, e metade do espaço em disco.
- **Cópia de segurança das amostras:** o `samples.db.bak` recebe só o que mudou. Uma amostra estragada volta sozinha da cópia.
- **Recuperar de um backup:** basta copiar o `samples.db` do backup para o `/share` com o nome `juntar_amostras.db`.
- **Correções:** se o App parasse logo depois de apagar alguém, a cópia do banco ficava com essa pessoa até a mudança seguinte. Uma conversão interrompida
  por disco cheio perdia as amostras do segundo modelo.
- **Para voltar:** as versões anteriores não abrem o formato novo. Restaure um backup do App feito antes da atualização.

## 1.11.0

- **Cadastros grandes:** cadastrar, renomear, aprender e apagar gravam só a pessoa alterada, sem preparar as amostras de todas. Com 5 mil pessoas,
  renomear passou de 4 s para 14 ms.
- **Menos memória:** as amostras não ficam mais guardadas duas vezes, em números e em texto. Com 5 mil pessoas, de 1,2 GB para 260 MB.
- **Comparação e abertura mais rápidas:** uma amostra nova não refaz mais a comparação inteira, e a leitura do cadastro leva menos tempo. As regras de
  reconhecimento são as mesmas.
- **Correção:** com o disco cheio, um nome recusado pelo banco podia ser dado como gravado e se perder ao reiniciar. Agora ele é gravado de novo.

## 1.10.0

- **Comparar versões:** o App passa a registrar a versão a cada partida. Em **Estatísticas > Consumo**, a tabela **Versões do App** mostra o processador e os
  tempos de cada uma.
- **Tempos do cadastro:** o App mede quanto leva para abrir e para gravar o cadastro.
- **Gráficos no celular:** a última data não passa mais da borda.

## 1.9.0

- **Uma pasta por amostra:** os números da amostra e os do segundo modelo ficam juntos. O arquivo é gravado uma vez e não muda mais. Eliminar uma
  amostra apaga a pasta dela.
- **Cadastro e configurações num banco próprio (`app.db`):** nomes, amostras suspensas, pares de pessoas diferentes, alertas, câmeras, regiões de
  exclusão, interruptores e ajustes. Ele não vence com os **Dias guardados**, tem uma cópia ao lado e é separado do histórico.
- **Menos reescrita:** renomear, suspender ou restaurar muda só o banco, sem regravar amostras.
- **Mais segurança:** o que muda junto é gravado junto. Se faltar energia ou espaço no meio, tudo fica como estava. Ao dizer que um visitante é
  alguém do cadastro, as amostras e a foto passam para a pessoa antes de a pasta do visitante ser apagada.
- **Apagar uma câmera** leva junto a região de exclusão e os interruptores dela.
- **Cópia exportada:** continua só com as pessoas. Endereços das câmeras e senhas não entram.
- **Conversão automática:** na primeira partida, conferida amostra por amostra. Os arquivos anteriores ficam guardados por 30 dias. As versões
  anteriores não abrem o formato novo: para voltar, restaure um backup do App feito antes da atualização.

## 1.8.0

- **Uma pasta por pessoa:** as amostras e a foto de cada pessoa ficam juntas, numa pasta com o ID dela, e com a versão anterior ao lado. Um
  arquivo estragado não afeta as outras pessoas, e apagar alguém apaga a pasta inteira.
- **Menos gravações:** o total de reconhecimentos, o último visto e a luminosidade do rosto em cada câmera passam para o banco. Antes, cada
  reconhecimento fazia regravar o cadastro inteiro. Agora o arquivo só muda quando o cadastro da pessoa muda.
- **Conversão automática:** na primeira partida, o App confere cada amostra e cada foto antes de usar as pastas, e guarda os arquivos anteriores
  por 30 dias. Se algo der errado, continua com os de antes e tenta de novo.

## 1.7.1

- **Log das versões anteriores:** a cópia para o banco falhava e era desfeita quando o histórico tinha uma passagem muito curta. Ela é feita de novo
  na primeira partida desta versão.

## 1.7.0

- **Estatísticas pelo ID da pessoa:** ao renomear alguém, tudo continua somado na mesma pessoa. Antes, o nome antigo e o novo apareciam separados.
- **Banco reorganizado:** cada passagem tem um número, e as semelhanças e leituras dela ficam ligadas a ele. A tabela de pessoas segue o cadastro
  e não vence com os **Dias guardados**. O banco recusa valores sem sentido, como uma quantidade negativa.
- **Conversão automática:** na primeira partida, o App converte o histórico existente e guarda o banco de antes por 7 dias. Se algo der errado,
  nada muda.
- **Log das versões anteriores:** na cópia para o banco, duas passagens que começaram no mesmo segundo não se misturam mais.
- **Consumo:** com mais de um ambiente, o processador podia ser medido duas vezes no mesmo minuto. Agora a medida é uma só.

## 1.6.0

- **Registros no banco, e não mais no log:** o resumo de cada minuto, as passagens com todas as leituras, os rostos ignorados, a luminosidade e os
  acontecimentos do dia a dia passam a ficar em tabelas do banco do App, pelo prazo de **Dias guardados**. No log ficam a partida, os
  avisos e os erros. Se o banco falhar, os registros voltam a sair no log.
- **Log das versões anteriores:** na primeira partida, o App copia para o banco o que o HA ainda guarda. O log antigo em si não pode ser apagado
  pelo App: o HA o remove com o tempo.
- **Estatísticas:** a barra de **Vídeo de alta qualidade aberto** não passa mais de 100%.

## 1.5.0

- **Estatísticas:** aba nova, por dia, 7 dias ou 30 dias, para todos os ambientes ou um só:
  - **Resumo:** passagens com e sem nome, rostos detectados e rejeitados, pessoas em cada ambiente e quem foi visto por último.
  - **Ambientes:** comparação entre eles, com tempo com alguém, horário mais ocupado, tempo de cada pessoa e luminosidade.
  - **Reconhecimento:** quanto cada pessoa é reconhecida e por que um rosto ficou sem nome.
  - **Consumo:** processador, memória e placa de vídeo usados pelo App, por câmera e por modelo.
- As passagens e o tempo em cada ambiente aproveitam o que já está no Histórico. Rostos e consumo são contados a partir desta versão.
- **Abas no celular:** em duas linhas, todas à vista.

## 1.4.15

- **Ver vídeo:** o vídeo do Juntar amostras pode ser visto na ficha da pessoa, no player do navegador, até ser apagado.
- **Pasta do vídeo:** o vídeo passa a ficar só no App: não aparece nas pastas do Home Assistant e não entra no backup. Para guardar em Mídia, como
  antes, ou em share, use o ajuste novo **Pasta do vídeo**.

## 1.4.14

- **Zoom na tela cheia:** aproxime com dois dedos e arraste com um. Dois toques ampliam ou voltam ao normal. Os quadrados dos rostos e a
  região de exclusão acompanham a imagem.

## 1.4.13

- **Página sempre atualizada:** com o App demorando mais de 2 segundos para responder, a página aberta parava no estado antigo até
  ser recarregada. Um pedido sem resposta também não a trava mais.
- **Depois de atualizar o App:** a página aberta passa a se recarregar sozinha nas abas Agora, Histórico e Câmeras.

## 1.4.12

- **Ligar o reconhecimento:** o stream principal não fecha e reabre mais logo depois de ligar. O tempo desligado contava como
  tempo sem movimento.

## 1.4.11

- **Data no log:** cada linha do log do App passa a mostrar a data antes da hora (`01/01/2027 06:53:24`). O HA guarda mais
  de um dia de log, e só com a hora os dias se confundiam.

## 1.4.10

- **Botões de girar no celular:** não ficam mais destacados depois do toque, como se continuassem apertados.

## 1.4.9

- **Região de exclusão:** continua válida quando a luz muda de uma vez, como ao apagar a lâmpada ou quando a câmera passa para o
  infravermelho. O App reconhece o lugar pelos contornos da imagem. Eles ficam só na memória, e nenhuma imagem é guardada.

## 1.4.8

- **Cor de cada pessoa:** fica guardada no cadastro. Não muda ao renomear, e quem for cadastrado recebe uma cor diferente das que já existem.
- **Ícones do Histórico:** cada pessoa aparece com a mesma cor da aba Agora, com um ícone para cada uma quando há mais de uma. Quem não
  foi identificado tem um ícone próprio, laranja, e **Ninguém** e **Câmera desconectada** também têm os seus.

## 1.4.7

- **Padrões novos na aba Ajustes:** **Tempo de presença** passa de 20 para 40 segundos, e **Intervalo com o ambiente vazio**, de 0,5 para
  1 segundo. Os valores que você já salvou não mudam.

## 1.4.6

- **Histórico no celular:** os filtros **Ambiente** e **Mostrar** ficam alinhados, com a mesma largura.
- **Ícones do Histórico:** a luminosidade tem as mesmas cores da aba Agora.
- **Reinício do App no Histórico:** os segundos até a câmera abrir não aparecem mais como **Câmera desconectada**. Se ela não abrir em
  30 segundos, ou cair depois, o registro continua sendo feito.

## 1.4.5

- **Aba Agora:** o ícone da luminosidade ganhou cor: amarelo com luminosidade normal, lilás com luminosidade baixa e vermelho com o
  infravermelho ligado.
- **Abas no celular:** as cinco cabem na tela, sem precisar arrastar a barra para achar a aba Ajustes.

## 1.4.4

- **Ficha da pessoa:** o total de **Reconhecimentos** aparece abreviado a partir de mil, como 3,6 mil e 13,2 mil. Só o texto muda: o
  contador continua exato.

## 1.4.3

- **Aba Agora:** **Na imagem agora** e **Fora de vista, sai em 00:12** passam a aparecer no cartão de cada pessoa, junto do nome e do ID, com a
  contagem de cada uma. Antes, havia uma só para o ambiente, sem indicar de quem era quando havia mais de uma pessoa.

## 1.4.2

- **Região de exclusão depois de reiniciar:** o App passa a guardar em disco os pontos das vistas mais recentes do lugar, e não só os de quando
  a região foi marcada. Assim, ao reiniciar ou atualizar com outra luz, a região pode continuar válida sem precisar de **Revalidar região**. Se a
  câmera girou nesse tempo, isso continua sendo percebido. São só números: nenhuma imagem é gravada.
- **Marcar a região no celular:** ampliar a imagem com dois dedos não marca mais quadradinhos. Os botões novos **Desfazer** e **Voltar à região
  salva** corrigem uma marcação feita sem querer, sem precisar desmarcar tudo.

## 1.4.1

- **Aba "Quem é?":** a ficha de um visitante abre em uma aba própria, que só existe nesse caso e substitui a aba Renomear. Ela mostra com quem
  o visitante mais se parece e, para a pessoa escolhida, o que mudaria no cadastro antes de decidir: quantas amostras entram, quantas saem, quantas
  ficariam suspensas, a comparação por ângulo e ambiente, e se a foto mudaria. O App indica se recomenda juntar.
- **Pessoa nova:** o cartão agora tem só o botão **Informar quem é**, que leva à mesma aba.
- **Resultado da junção:** a mensagem e o log informam também quantas amostras foram substituídas.

## 1.4.0

- **Aviso na primeira abertura:** em uma instalação nova, a página mostra as condições de uso: uso não comercial, modelos de terceiros,
  consentimento das pessoas e limites. O App só baixa os modelos e inicia o reconhecimento depois do aceite. Quem já usa o App não vê o aviso.

## 1.3.99

- **Página só para administradores:** o App recusa usuários do HA que não são administradores, mesmo que saibam o endereço da página.
  É preciso ter o Supervisor 2026.10.4 ou mais novo; em um mais antigo, a página pede para atualizá-lo.

## 1.3.98

- **Pessoa nova na aba Agora:** um cartão mostra a foto de quem espera um nome e abre direto a tela para informar quem é. Ele fica até você
  resolver, mesmo que a oferta de cadastro encerre porque outra pessoa apareceu ou porque o App reiniciou.
- **Já é cadastrada:** no cartão da pessoa nova, dá para dizer que ela é alguém da galeria, sem precisar abrir a ficha do visitante.
- **Aproveitar as amostras:** ao dizer quem é, escolha entre passar as amostras para essa pessoa ou descartá-las. Antes, eram sempre
  descartadas. As que parecerem de outra pessoa ficam suspensas.
- **Ficha de visitante:** abre na parte **Renomear**.

## 1.3.97

- **App pronto para baixar:** o HA não monta mais o App no próprio aparelho. Instalar e atualizar fica mais rápido e usa menos processador.
- **Backup bem menor:** o programa do App e os modelos baixados não entram mais no backup do HA. Pessoas, amostras, fotos, ajustes e
  histórico continuam nele. Para restaurar o App, é preciso ter internet.
- **Instalação nova sem câmera:** o App inicia vazio, e a primeira câmera é acrescentada na página. Antes, ele parava.
- **Licença:** PolyForm Noncommercial 1.0.0, com os termos dos modelos de rosto em `TERCEIROS.md`.

## 1.3.96

- **Placa de vídeo com menos memória:** os modelos de reserva do processador não ficam mais prontos na memória. Se a placa falhar, eles
  são carregados na hora, em alguns segundos.
- **Dois ajustes novos, desligados de fábrica:** *Conferir as respostas da placa* e *Manter modelos de reserva na memória*. Com os
  dois ligados, funciona como na 1.3.95.
- **App sem o Home Assistant:** o mesmo App também roda em um contêiner comum, com login próprio. Dentro do HA, nada muda.

## 1.3.95

- **Cadastro de câmera:** os exemplos do sensor de movimento seguem o padrão de nomes do App (`binary_sensor.movimento_no_ambiente_sala`).

## 1.3.94

- **Ficha da pessoa:** os cartões dos dados e da câmera têm a mesma altura, com o ID e o cadastro ao lado da foto e o restante abaixo.
- **Nota da foto:** a ficha volta a mostrar a nota, de 0 a 1000, com um botão que explica as faixas.

## 1.3.93

- **Ficha da pessoa em abas:** Juntar amostras, Trocar foto, Renomear, Amostras e Apagar. Os dados da pessoa e a câmera
  ficam sempre à vista, acima das abas.
- **Uma escolha de câmera só na ficha**, ao lado do vídeo, para Juntar amostras e Trocar foto. Ela fica salva e não muda com uma tarefa em andamento.

## 1.3.92

- **Região de exclusão inválida em outra cor:** os quadradinhos ficam em vermelho com a região válida e em âmbar com ela inválida.
- **Ver a região no vídeo:** na aba Agora e na ficha da pessoa, um ícone mostra ou oculta a região de exclusão sobre a imagem.
- **Marcar rostos na ficha da pessoa:** o mesmo ícone da aba Agora aparece também na câmera do Juntar amostras e do Trocar foto.

## 1.3.91

- **Marcar rostos na aba Agora:** um ícone ao lado do nome do ambiente liga e desliga os quadrados dos rostos no vídeo, sem ir à aba Câmeras.

## 1.3.90

- **Usar a placa de vídeo** (aba Ajustes, desligada no padrão): os modelos que procuram e reconhecem rostos, e o segundo modelo, podem rodar na
  placa de vídeo Intel, com menos uso do processador. As respostas são conferidas com as do processador na partida e de tempos em tempos.
  Se a placa falhar ou responder diferente, o App volta sozinho ao processador. A partida demora mais com a opção ligada.
- O App traz o driver da Intel que funciona em placas antigas, como a UHD 600 do Celeron J4125.

## 1.3.89

Menos uso do processador:

- **Malha facial:** só é desenhada com a página do App aberta na aba Agora.
- **Ambiente vazio e parado:** depois de 10 s sem nada mudar na imagem, o App espera o dobro do "Intervalo com a câmera parada" (5 s, no
  padrão) entre uma procura e outra. Se algo mudar, ele procura na hora.
- **Sem depender do sensor de movimento:** o próprio App percebe que o ambiente está parado, também em câmeras sem sensor no Home
  Assistant ou com ele indisponível. O sensor continua valendo como ajuda, quando existe.
- **Luminosidade:** medida uma vez por segundo com a imagem parada, no lugar de em todo quadro.

## 1.3.88

- **Sem artigo nos nomes:** os textos usam sempre "ambiente" e o nome dele, como "Reconhecimento no ambiente Sala". O campo Artigo saiu do
  cadastro de câmera e das opções do App. Os identificadores das entidades não mudam.

## 1.3.87

- **Nomes padronizados dos sensores:** "Quem está no ambiente Sala" (`sensor.quem_esta_no_ambiente_sala`) e "Pessoa confirmada no ambiente
  Sala" (`sensor.pessoa_confirmada_no_ambiente_sala`), com o nome do ambiente sempre no fim. O nome exibido muda sozinho. O identificador
  (`sensor...`) só é novo em instalação nova: nas que já existem, o Home Assistant mantém o antigo até você renomeá-lo.

## 1.3.86

- **Menos entidades no Home Assistant:** ficam só as que servem às automações. Em cada ambiente: quem está, pessoa confirmada, região de
  exclusão inválida e os interruptores de reconhecer e de confirmar. Em comum: o interruptor geral e o aviso de pessoa nova. As que ficam
  mantêm os nomes, então painéis e automações que as usam não mudam.
- **As outras são removidas automaticamente** (vídeo, fotos, luz, contagem, passagens, ângulo, cadastro, galeria, amostras, Juntar amostras e
  Trocar foto). Tudo isso continua na página do App. Se um painel ou uma automação sua usa alguma delas, ajuste antes de atualizar.
- **Confiança da pessoa confirmada:** agora só no atributo `confianca` do sensor Pessoa confirmada.

## 1.3.85

- **Ângulo do rosto ao vivo na aba Agora**, com o botão "Medir ângulo do rosto" ligado.
- **Vídeo da página com menos atraso:** o navegador não guarda mais quadros à toa. No teste, a página ficou 0,15 s atrás do vídeo do
  Home Assistant, sem perder quadros.

## 1.3.84

- **Textos de situação padronizados:** Luminosidade normal, Luminosidade baixa, Infravermelho ligado, Câmera conectada, Câmera desconectada e
  Reconhecimento desligado, na página, no histórico, no log e no sensor da luz. No Home Assistant, os sensores "Quem está" continuam com os
  valores "Desligado" e "Sem câmera", usados em painéis e automações.
- **Campos com inicial maiúscula** nas tabelas, no histórico e nos detalhes da página.

## 1.3.83

- **Câmeras pela página do App:** acrescentar, editar, testar e remover câmeras. O teste mostra uma imagem antes de salvar. A senha salva nunca
  aparece. Mudar o nome do ambiente não troca mais as entidades do Home Assistant, porque cada câmera passou a ter um identificador fixo.
- **Aba Ajustes:** limites do reconhecimento, aprendizado, ritmo, processamento e dias do histórico, com o valor padrão ao lado. Parte deles vale
  na hora; os outros reiniciam o App.
- **As opções do App no Home Assistant foram copiadas** para a página, uma única vez. Daqui em diante vale o que estiver na página: mudar
  câmeras e ajustes nas opções do App não tem mais efeito. Renomear IDs, apagar IDs e exportar a galeria continuam nas opções.
- **Foto e malha facial na aba Agora:** os botões "Foto do cadastro na lista" e "Malha facial na lista" passam a valer também na página.
- **Situação na aba Agora:** mostra se a pessoa está à vista, em quanto tempo o ambiente fica vazio e quem está confirmado.

## 1.3.82

- **Aba Histórico na página do App:** quem esteve em cada ambiente, cada passagem com o motivo e as mudanças de luz, com filtro por ambiente e
  por tipo. O App guarda 30 dias no próprio banco, só com texto e números, sem imagem. O histórico começa vazio nesta versão.

## 1.3.81

- **Aba Pessoas na página do App:** galeria com foto, amostras e último reconhecimento, e a ficha de cada pessoa. Na ficha: renomear, apagar,
  "É esta pessoa", Juntar amostras e Trocar foto, com a câmera ao lado, e as amostras por ângulo, por ambiente e uma a uma.
- **Pessoa nova pela página:** a foto e o campo do nome aparecem na aba Pessoas. O cadastro só é aceito para a foto que estava na tela.
- **Amostras suspeitas, suspensas e pares parecidos** também ficam na aba Pessoas, com os botões Restaurar e São pessoas diferentes.
- **Vídeo contínuo na página:** a câmera aparece com todos os quadros, como no Home Assistant, sem recodificar. Se o navegador não aceitar o
  formato, continuam as imagens de antes. Nada é gravado.
- **Botões de girar redesenhados:** controle redondo com setas cheias e a câmera no centro, com os passos ao lado. Ocultar imagem e Tela cheia
  viraram ícones no topo do cartão.
- **Cartões iguais:** o aviso de ambiente vazio tem o mesmo tamanho do cartão de uma pessoa.

## 1.3.80

- **Correção:** ao restaurar a única amostra de uma pessoa, que continua no cadastro mesmo suspensa, ela voltava em dobro.

## 1.3.79

- **Imagem ao vivo na página do App:** a aba Agora mostra a câmera de cada ambiente, com opção de tela cheia e de ocultar a imagem. Os quadrados
  dos rostos aparecem com o botão de marcar os rostos no vídeo ligado. A imagem só é preparada com a aba aberta e não é gravada.
- **Girar a câmera pela página:** câmeras com movimento ganham os botões de direção e o **Passo do movimento**, de Ajuste fino a Máximo. O App fala
  direto com a câmera (ONVIF), com o usuário e a senha que já estão no endereço dela (`source`). Sem movimento, os botões não aparecem.
- **Ambiente vazio no mesmo cartão:** "Ninguém" e os outros avisos aparecem no cartão das pessoas, em cinza.
- **Situação com ícones:** a câmera e a luz de cada ambiente aparecem separadas, cada uma com o seu ícone.

## 1.3.78

- **Termos da luz:** o sensor **Luz** de cada ambiente, o log e os resultados do Juntar amostras passam a dizer **Luminosidade normal** e
  **Baixa luminosidade**, no lugar de "Luz normal" e "Pouca luz". **Infravermelho** não muda.
- **Atenção:** uma automação que compare o sensor com "Luz normal" ou "Pouca luz" precisa usar os textos novos.
- **Página do App:** na aba Agora, a luz não aparece mais repetida ("Luz: Luz normal").

## 1.3.77

- **Aba Agora com a cor de cada pessoa:** quem está no ambiente aparece com o nome na cor dela, a borda colorida à esquerda e o ID, como na lista do
  painel do Home Assistant. A cor é a mesma da galeria. Visitante e pessoa nova aparecem em cinza.

## 1.3.76

- **Página do App com abas:** **Agora** mostra quem está em cada ambiente, a luz e a situação da câmera. **Câmeras** reúne os botões de cada
  câmera, o interruptor geral e a região de exclusão, que passou a ter o mesmo visual. Um botão muda junto na página e no Home Assistant.
- **Botões criados a partir da câmera:** a página e o Home Assistant usam a mesma lista de botões. Cada câmera mostra só os que se aplicam a ela.
- **Usar o sensor de movimento da câmera:** botão novo, só para câmera com a opção `motion_entity`. Desligado, o App usa apenas a detecção de
  movimento própria. Ele começa ligado, como já funcionava.
- **Aviso na página:** com uma região de exclusão inválida, as abas mostram um aviso em vermelho com o atalho para abri-la.
- **Correção:** ao recusar um pedido, a página podia perder a conexão antes de receber o motivo.

## 1.3.75

- **Revalidar região de exclusão:** quando a região deixa de ser válida, a página continua mostrando os quadradinhos salvos, com o aviso em
  vermelho. Se eles estiverem sobre o lugar certo, o botão novo **Revalidar região** volta a usá-los com a imagem atual, sem marcar tudo
  novamente. Se a câmera mudou de lugar, marque uma nova região.
- **Aviso no Home Assistant:** cada ambiente ganhou o sensor **Região de exclusão inválida**, para mostrar no painel. Ele liga depois de
  2 minutos seguidos sem a região ser válida e desliga quando ela é revalidada ou volta a ser reconhecida.

## 1.3.74

- **Lista de quem está no ambiente sem imagem à toa:** com **Foto do cadastro** e **Malha facial** desligadas, a lista só repetia em imagem o nome
  que o sensor **Quem está** já informa. Agora, nesse caso, o App não gera nem envia a imagem. Ao ligar um dos dois, ela volta na hora.
- **Atenção:** um cartão que mostre a câmera **Lista de quem está** com os dois desligados passa a exibir "Foto e malha desligadas".
  Para ver os nomes nessa situação, use o sensor **Quem está**.

## 1.3.73

- **Região de exclusão que deixou de ser válida:** depois de girar a câmera, a página podia continuar mostrando os quadradinhos antigos, no lugar
  errado, e dizendo "conferindo" sem fim. Agora ela só desenha a região **válida**. Se em 30 segundos o App não reconhecer o lugar,
  a página e o log dizem que a região **não é válida**. Ela continua guardada e volta a ser válida se a câmera retornar
  à posição anterior. No log, `valendo` passou a ser `válida`.
- **Textos mais formais:** avisos, log, opções e documentação trocaram expressões como "não deu para", "não tem volta" e "continua valendo"
  por "não foi possível", "esta ação não pode ser desfeita" e "permanece em uso".

## 1.3.72

- **Quem a região de exclusão ignorou:** o log agora diz, para cada rosto ignorado, a hora, por quanto tempo, o tamanho e onde ele estava.
  Parado é a foto da tela; andando pode ser uma pessoa, e então a região está escondendo alguém. Só números: nenhuma imagem é gravada.

## 1.3.71

- **Erro na região de exclusão:** quando a luz mudava, a conferência da região dava erro (`ValueError`) a cada poucos segundos, e aquele
  quadro do ambiente não era analisado. Acontecia só na 1.3.70, com uma região marcada.

## 1.3.70

- **Região de exclusão sem desligar à toa:** a luz mudando ao longo do dia, ou uma cadeira, uma coberta e um monitor saindo do lugar,
  podiam parecer um giro da câmera. Agora, se pontos espalhados pela imagem continuam parados, a câmera não girou; e poucos pontos em
  comum, ou pontos num canto só, não bastam mais para dizer que ela girou.
- O App acompanha a mudança de luz guardando, só na memória, os pontos de até 6 vistas do mesmo lugar. O quanto a imagem já andou é
  somado de uma para outra, para que um giro lento também seja percebido.

## 1.3.69

- **Região de exclusão:** o App ganhou uma página no Home Assistant (**Abrir interface web**, na tela do App). Nela você marca, em
  quadradinhos sobre a imagem da câmera, uma tela ou um quadro que mostra fotos de pessoas. Dentro da região, um rosto pequeno não
  conta como pessoa, não acelera a busca e não abre oferta de cadastro. Quem passa na frente tem o rosto maior e continua sendo
  reconhecido.
- Se a câmera girar, a região para de valer sozinha, e volta quando a câmera voltar ao mesmo lugar. O App percebe isso comparando
  pontos da imagem. Só esses pontos, em números, ficam guardados: nenhuma foto.

## 1.3.68

- **Foto numa tela que acende e apaga:** as leituras reprovadas na prova de vida agora se somam pelo lugar na imagem, mesmo que o rosto
  suma e volte. Antes, cada volta recomeçava a contagem, e a mesma foto aparecia várias vezes como "Desconhecido". Uma leitura
  aprovada ali, ou o rosto sair do lugar, desfaz a marca.
- Cada passagem informa **onde o rosto estava na imagem** e se ficou parado, no log e no atributo `posicao` do sensor Passagens. Um
  rosto sempre parado no mesmo ponto é uma tela, um quadro ou um objeto.
- O motivo "foto ou tela, ou rosto perto demais da câmera" virou dois: "não passou na prova de vida" e "rosto perto demais da câmera".

## 1.3.67

- **Cadastro de quem não para na frente da câmera:** as imagens boas de passagens diferentes da mesma pessoa, no mesmo ambiente e em
  até 5 minutos, agora são somadas para abrir a oferta. Antes, cada passagem recomeçava do zero, e quem só passava nunca chegava às
  8 imagens. Continuam valendo só imagens com qualidade e de rostos bem parecidos entre si.

## 1.3.66

- A oferta de cadastro de uma pessoa nova **não encerra mais** porque alguém conhecido foi visto em **outro ambiente**. Antes, bastava
  quem estava em outro ambiente virar o rosto e voltar. No mesmo ambiente, continua como antes.
- Com a oferta aberta, só o ambiente da pessoa nova fica no ritmo rápido, e por até um minuto depois de ela ser vista. Antes, todas as
  câmeras ficavam aceleradas até a oferta acabar.

## 1.3.65

- **Menos processador com o ambiente parado:** um enfeite ou um canto escuro que o detector confunde com rosto de vez em quando não
  mantém mais a busca acelerada. Com a imagem parada e o sensor de movimento da câmera desligado, um rosto que se repete no mesmo
  lugar é procurado uma vez por segundo. Qualquer movimento, um rosto em outro lugar ou uma pessoa que fica na imagem voltam ao
  ritmo rápido na hora. Juntar amostras e a confirmação de pessoas seguem no ritmo rápido.
- Num ambiente vazio e sem movimento, um rosto visto só de relance não muda mais o ambiente para "Alguém não identificado".

## 1.3.64

- A **foto numa tela ou num porta-retratos** não conta mais como pessoa no ambiente. Ela é reconhecida por não sair do lugar e nunca
  passar na prova de vida. Antes, o ambiente ficava em "Alguém não identificado" enquanto a tela estivesse acesa, e o App
  reconhecia a foto em toda imagem, o que mais que dobrava o uso do processador.
- **Juntar amostras:** a foto ao fundo não descarta mais os rostos de quem está sozinho no ambiente.
- A regra leva alguns segundos e nunca tira o nome de quem já foi reconhecido.
- O log só diz que o cadastro de uma pessoa nova está disponível quando ele está mesmo. Antes, dizia ainda juntando as imagens.

## 1.3.63

- **Juntar amostras** agora guarda também os rostos **virados para o lado**, até uns 60 graus, se tiverem qualidade. Antes, quase todo
  rosto virado era descartado, e os conjuntos de amostras da esquerda e da direita ficavam vazios mesmo com a pessoa virando bastante.
  Quem já juntou amostras precisa repetir para ganhar as de lado.
- Um rosto de lado só entra se for da pessoa que o App já acompanha desde um rosto de frente, ou que ele já reconheceu. O cadastro de
  pessoa nova e o aprendizado automático continuam só com rosto de frente.
- O resultado do Juntar amostras diz separadamente quantos rostos foram descartados por estarem virados demais, de lado e sem
  qualidade, ou pequenos.

## 1.3.62

- A foto do cadastro agora considera o **olhar**: quem está com a cabeça reta, mas olhando para baixo (para o monitor, por exemplo),
  fica com nota ruim. Antes, essa foto passava por boa e impedia a troca por uma melhor. Vale para a foto do cadastro, para a que o
  App troca sozinho e para **Trocar foto do ID**. As amostras e o reconhecimento não mudam.
- As notas das fotos guardadas antes desta versão caem, para que uma foto aceitável nova tome o lugar delas. As fotos atuais
  continuam aparecendo até isso acontecer.

## 1.3.61

- Quem anda pelo ambiente não é mais tratado como o "rosto ignorado" (um bicho deitado, por exemplo) só por passar perto do lugar dele.
  A marca desse lugar se espalhava pelo ambiente, e o App perdia as melhores imagens de quem ainda não tinha cadastro.
- Um rosto ignorado que sai do lugar é conferido na hora, sem esperar 3 segundos. Um bicho parado continua ignorado.
- **Segundo modelo na dúvida**: a amostra que resume um cadastro ou um Juntar amostras agora também vale para ele. Antes, ela ficava de fora.

## 1.3.60

- Nova opção **Segundo modelo na dúvida**, que vem **desligada**. Quando o reconhecimento acha alguém parecido, mas sem certeza
  (rosto escuro, borrado ou pequeno), um modelo maior confere os melhores rostos da passagem e pode confirmar o nome, cerca de
  1 segundo depois. Ele nunca dá o nome de outra pessoa, não ensina a galeria e não conta como pessoa confirmada.
- Ele precisa de amostras próprias: depois de ligar, use **Juntar amostras** com cada pessoa. Ele só ajuda quem tem 10 ou mais.
- Ligada, a opção baixa 174 MB na primeira vez e usa mais memória e processador. Desligada, o reconhecimento não muda.
- O App fica maior para instalar, por causa da biblioteca OpenVINO.

## 1.3.59

- Corrige uma lentidão da 1.3.58 com poucas câmeras: cada modelo usava só um núcleo, mesmo com núcleos sobrando, e a procura por
  rostos demorava quase o dobro. Agora os núcleos são divididos entre as câmeras (ex.: 2 câmeras em 4 núcleos, 2 núcleos para cada).

## 1.3.58

- O App agora analisa **várias câmeras ao mesmo tempo**, uma por núcleo do processador, em vez de uma de cada vez. Com movimento em
  várias câmeras, cada uma é analisada mais vezes por segundo. O reconhecimento em si não muda.
- Novo botão **Analisar câmeras ao mesmo tempo** na aba Configuração, já ligado. Desligado, volta a fila de antes. Com uma câmera só,
  nada muda.
- Em paralelo, cada modelo usa um núcleo por câmera, e a opção "Núcleos de CPU" não é usada.

## 1.3.57

- Um objeto parado confundido com um rosto não faz mais o App reabrir o stream principal várias vezes seguidas, achando que ele travou.
  Ele reabre uma vez para tirar a dúvida; se nada mudar, aquele lugar só pode causar outra reabertura depois de 30 minutos.
- Um travamento de verdade continua sendo resolvido na hora: um rosto em qualquer outro lugar conta como antes.

## 1.3.56

- Um objeto parado confundido com um rosto não mantém mais a busca por rostos acelerada com o ambiente vazio. A proteção do "rosto
  ignorado" não o pegava, porque só contava os quadros em que o stream principal também achava um rosto.
- Movimento, ou um rosto em outro lugar, continua acelerando na hora. Se o principal achar um rosto no lugar do objeto, também.
- O log mostra quando um objeto é identificado (tamanho e posição).

## 1.3.55

- **Juntar amostras** não recusa mais os rostos bons quando um objeto parado (ex.: um enfeite) é confundido com um rosto. Antes, ele
  contava como uma segunda pessoa e o resultado dizia "com mais de um rosto na imagem" com a pessoa sozinha.
- Detecções fracas, pequenas demais ou de rostos ignorados também não contam mais como outra pessoa.

## 1.3.54

- Os textos do App, das configurações e da documentação dizem **ambiente** em vez de "cômodo" ou "sala", porque o App também serve
  para empresas. Os nomes das entidades e as opções continuam iguais.
- **Atributos com nome novo:** `comodo` (amostras e passagens) virou `ambiente`, e `amostras_por_comodo` (Pessoas cadastradas)
  virou `amostras_por_ambiente`. Quem usa os nomes antigos em painéis ou automações precisa trocar.

## 1.3.53

- Botão **Apagar vídeo do Juntar amostras**: apaga na hora o vídeo do ID escolhido, sem esperar a 1 hora. As amostras ficam.

## 1.3.52

- **Gravar vídeo do Juntar amostras** (interruptor novo, vem desligado): ligado, o botão **Juntar amostras do ID** também
  grava o vídeo da câmera escolhida, enquanto ele estiver ativo, para conferir depois o que ela viu. É a exceção à regra de não
  gravar vídeo: desligado, nada muda.
- Fica só o último vídeo de cada pessoa, em **Mídia > reconhecimento_facial**, na qualidade original da câmera e sem áudio.
  Ele é apagado 1 hora depois de terminar, também se o App reiniciar. **Cancelar e descartar** e **Apagar ID** o apagam na hora.
- O sensor **Vídeo do Juntar amostras** mostra se está gravando e até quando cada vídeo fica guardado.
- O App passa a ter acesso à pasta de mídia do HA.

## 1.3.51

- **Tempo do Juntar amostras** vai até 360 s (antes, 180 s), para esperar os momentos em que a pessoa fica de frente para a
  câmera. O tempo já escolhido não muda. Use com a pessoa sozinha: alguém sem cadastro poderia entrar no lugar dela.

## 1.3.50

- **As amostras antigas vão dando lugar às novas**: no **Juntar amostras** e no aprendizado, a amostra nova quase igual a
  uma guardada (0,85 ou mais) era sempre recusada. Agora, com nota de 0,10 ou mais, ela entra no lugar da guardada de
  formato antigo (sem ângulo ou sem nota). Entre duas do formato atual e do mesmo ângulo, fica a de melhor nota.
- A amostra do cadastro nunca sai, e a de uma luz não tira a da outra.
- Cada amostra passa a ter o número do seu formato: se ele mudar de novo, a mesma regra renova a galeria.
- O resultado do Juntar e o log mostram quantas de formato antigo saíram.

## 1.3.49

- **Correção:** a lista podia continuar com o nome de quem já saiu, com o cartão dizendo que o cômodo está vazio. A lista
  vazia só era enviada na hora em que mudava; agora é reenviada a cada 5 s, como a lista com alguém.
- **Correção:** quando o nome de alguém vencia, "Alguém não identificado" podia aparecer por alguns segundos, por causa dos
  últimos rostos dessa mesma pessoa.

## 1.3.48

- **Correção:** com um rosto sem nome no cômodo, o sensor mudava para "Alguém não identificado", mas a imagem da lista
  continuava com o texto de cômodo vazio.

## 1.3.47

- **Alguém não identificado**: quando o App vê um rosto e não consegue dar o nome, o sensor **Quem está** mostra isso, e não
  mais "Ninguém". Vale também para a contagem até o cômodo ficar vazio, e o atributo `nao_identificado` diz o mesmo.
  Bicho ou objeto confundido com rosto não conta, e com alguém com nome no cômodo o texto não muda.
- O log mostra, em cada passagem, a nitidez, a velocidade e a semelhança de cada leitura do rosto e por que ela começou, para
  descobrir por que quem passa andando não é reconhecido. São só números: nenhuma imagem é guardada, e o reconhecimento não
  mudou.

## 1.3.46

- **Juntar amostras com nota mínima**: quem já tem 15 amostras ou mais naquela luz não recebe mais rosto com nota abaixo de
  0,10. Com menos que isso, todo rosto bom continua entrando.
- O limite saiu de 48 mil rostos de fotos: abaixo de 0,10, mais de 70% das amostras quase não reconheciam a própria
  pessoa. De 0,10 a 0,35 elas ajudam nos rostos fracos, sem trazer trocas de nome no teste, e continuam entrando.
- O resultado mostra quantos rostos foram recusados pela nota. As amostras já guardadas não mudam.

## 1.3.45

- **Pessoas cadastradas** mostra quantas amostras cada pessoa tem em cada conjunto de ângulo, em luz normal e em pouca luz
  (`amostras_por_angulo`), para o painel mostrar uma tabela com todos.

## 1.3.44

- **Amostra melhor toma o lugar da pior**: com o cadastro cheio, saía a amostra mais repetida, sem olhar a qualidade, e uma
  ruim podia tirar uma boa. Agora, das duas mais parecidas, sai a de pior qualidade.
- **Três conjuntos por ângulo** em cada luz: de frente (até 20° para cada lado), virado para a esquerda e virado para a
  direita, com até 45 amostras cada. Uma de lado não disputa mais lugar com uma de frente.
- As amostras atuais continuam. As de antes da 1.3.33, sem ângulo, ocupam só o espaço que sobra e são as primeiras a sair.
- Em 48 mil rostos de fotos, contando só os que o App aceita guardar, o acerto foi de 83% para 89%. Nas câmeras ainda não
  foi medido.
- **Juntar amostras** guarda as melhores de cada ângulo, e não as primeiras que apareceram, e o resultado mostra quantas
  foram aceitas, trocadas e recusadas, com o motivo, e quantos rostos foram descartados.
- **Correção:** ao parar antes do fim, o resultado do Juntar amostras mostrava o tempo escolhido, e não o que passou.

## 1.3.43

- **Apagar um ID pelo Home Assistant, sem reiniciar o App**: escolha em **ID para editar** e aperte **Apagar ID**. Para quem
  tem nome, é preciso digitá-lo antes em **Nome para confirmar**. Não tem volta.
- **É esta pessoa**: quando um visitante era alguém já cadastrado (por exemplo, num ângulo ruim), escolha a pessoa em
  **Pessoa certa**. O visitante é apagado e nenhuma amostra ou foto dele passa para ela.
- Ao apagar, o ID sai na hora de quem está à vista, da oferta de cadastro e das conferências, e também da cópia de segurança
  da galeria (`gallery.json.bak`), que antes guardava os dados até a gravação seguinte.

## 1.3.42

- **Menos CPU com o vídeo principal aberto**: a imagem 1920x1080 chega como sai da placa de vídeo, com metade do tamanho e a
  mesma resolução, e o App converte para o formato dos modelos só o rosto e a volta dele. Num notebook, cada imagem gastou
  64% menos no ffmpeg e 47% menos para chegar ao App; no servidor ainda não foi medido.
- Em 1.200 rostos de teste, de 24 px para cima, os dois formatos acharam os mesmos rostos e reconheceram praticamente igual.
- O log mostra `formato compacto` e o padrão de cor de cada câmera ao conectar. Sem a placa de vídeo reduzindo a imagem, nada muda.

## 1.3.41

- **Menos CPU com o sensor de movimento das câmeras**: o App perguntava ao Home Assistant o estado de cada sensor a cada 0,5 s,
  o que gastava 2,2% de um núcleo com duas câmeras. Agora o Home Assistant avisa quando o sensor muda.
- Se os avisos falharem (por exemplo, com o Home Assistant reiniciando), o App volta a perguntar e tenta de novo a cada 30 s.

## 1.3.40

- **Menos CPU para ler o vídeo**: o ffmpeg calculava uma soma de verificação de todos os pixels de cada imagem, que o App não
  usa. Num notebook, sem ela cada imagem 1920x1080 gastou cerca de um terço a menos; no servidor ainda não foi medido.
- **CPU de cada parte do App no log**: a cada minuto, a linha `[CPU do App por parte]` mostra quanto foi para procurar rostos,
  reconhecer, qualidade, receber as imagens, painel e o resto.

## 1.3.39

- **Novo modelo para procurar rostos, com opção de voltar ao anterior**: em **Modelo que procura rostos**, `scrfd` é o novo
  padrão e `retinaface` é o usado até a 1.3.38. Em 6.054 fotos, com a mesma quantidade de alarmes falsos, o SCRFD achou 95,8%
  dos rostos (antes 93,5%) e 84,8% dos de perfil (antes 74,5%). Gastou cerca de 20% menos CPU por procura em um notebook;
  no servidor ainda não foi medido.
- A galeria não muda: as amostras servem para os dois modelos.
- Se o modelo novo não puder ser baixado, o App avisa no log e usa o anterior.

## 1.3.38

- **Menos CPU com alguém parado de lado para a câmera**: o App reconhecia de novo o mesmo rosto em toda detecção até ter
  certeza. Agora, quem já foi reconhecido e está parado de perfil é conferido 1 vez por segundo. Quem ainda não foi
  reconhecido, está andando, se mexe ou vira o rosto continua sendo analisado em toda detecção.
- O resumo de minuto do log mostra quantos rostos esperaram (`esperaram=`).

## 1.3.37

- **O vídeo das câmeras abre mais rápido**: o App não espera mais o ffmpeg estimar o ritmo do vídeo antes da primeira
  imagem. Medido em uma câmera, fora do servidor: 0,4 s em vez de 1,1 s. Quem passa rápido tem mais chance de ser visto.
- O log mostra em quantos segundos cada vídeo abriu.

## 1.3.36

- **Medir ângulo do rosto** mostra ao vivo também o ângulo vertical: "virado (lateral +30°, vertical -15°)". Positivo é
  olhando para baixo e negativo, para cima, sempre em relação à câmera.
- O resumo da **última passagem** também ganha sinal: o ângulo típico, com o sinal do lado em que o rosto ficou mais tempo,
  e o menor e o maior de cada um (`lateral_min`, `lateral_max`, `vertical_min` e `vertical_max`).

## 1.3.35

- **Medir ângulo do rosto** mostra o sinal do ângulo ao vivo, como nas amostras: "virado (+30°)" de um lado e
  "virado (-30°)" do outro. Qual lado é o positivo depende da câmera, que pode estar com a imagem espelhada.

## 1.3.34

- **Novo sensor "Amostras do ID escolhido"**: para a pessoa escolhida em **ID para editar**, mostra a câmera, a data, como
  entrou, a luz, o tamanho do rosto, o ângulo, o brilho e a qualidade de cada amostra. As de antes da 1.3.33 são só contadas.

## 1.3.33

- **Cada amostra nova guarda de onde veio**: câmera, data, como entrou (cadastro, Juntar amostras ou aprendizado),
  tamanho do rosto, ângulo, brilho e qualidade. Serve para saber quais amostras são fracas. Os dados ficam dentro da
  própria amostra e vão junto quando ela é suspensa, restaurada ou passa para outra pessoa.
- **Pessoas cadastradas** mostra, em `amostras_por_comodo`, quantas amostras vieram de cada câmera. As de antes desta
  versão aparecem como "origem desconhecida".
- O formato da galeria mudou, e a atual é convertida sozinha, com as mesmas amostras. A antiga fica guardada por 30 dias
  em `/data/gallery.json.formato3`. **As versões até a 1.3.32 não abrem o formato novo**: para voltar, restaure um backup
  do App feito antes desta atualização.

## 1.3.32

- **Confirmar pessoas**: cada recusa agora sai no log com a semelhança, a prova de vida, o tamanho e a posição do rosto,
  o ângulo e o brilho, até 30 por minuto em cada câmera. Serve para achar por que alguém não é confirmado. Nenhum limite
  mudou, e nenhuma imagem é guardada.

## 1.3.31

- **O vídeo da câmera abre mais rápido.** O App descartava o começo do vídeo, com a primeira imagem completa, e
  esperava a próxima. Nos testes, a primeira imagem passou a chegar em cerca de 2 s, em vez de 4,5 s. Isso também
  deve reduzir as aberturas só com imagem verde.

## 1.3.30

- **Confirmar pessoas**: quem volta ao cômodo começa uma confirmação nova. Antes, a confirmação já vencida da visita
  anterior ainda era conferida no primeiro quadro, e o log dizia de novo que a pessoa "não está mais confirmada".

## 1.3.29

- Novo botão **São pessoas diferentes**, para parentes muito parecidos. Entre dois cadastros que se parecem demais o App
  só avisava, porque podiam ser a mesma pessoa com dois nomes. Escolha o par em **Par parecido** e confirme: a partir
  daí, uma amostra de um no cadastro do outro também pode ser suspensa. As outras exigências continuam iguais.
- **Desfazer pessoas diferentes** volta atrás. O que já estava suspenso continua suspenso, e pode ser restaurado.
- Novo sensor **Pares parecidos**: quantos pares esperam a sua resposta, com a semelhança entre os dois.

## 1.3.28

- **Proteção do cadastro contra amostras de outra pessoa.** Quando evidências fortes mostram que uma amostra é de
  outra pessoa cadastrada, ela é suspensa: sai do reconhecimento e do aprendizado, mas não é apagada.
- A conferência também vale na entrada: cadastrar com um nome que já existe, juntar um visitante a alguém ou usar
  **Juntar amostras do ID** não coloca mais amostras de outra pessoa no cadastro, nem tira o lugar das boas.
- **Restaurar amostra suspensa**: escolha em **Amostra suspensa para restaurar** e aperte o botão. Ela volta ao
  mesmo lugar e não é mais suspensa.
- Novos sensores **Amostras suspeitas** (só aviso) e **Amostras suspensas**, com o motivo de cada uma.
- Nada é suspenso com poucas amostras, quando seria mais de um terço do cadastro, ou quando os dois cadastros podem
  ser a mesma pessoa. Nesses casos o App só avisa.
- Nova opção **Suspender amostras de outra pessoa** (ligada). Desligada, o App só avisa.

## 1.3.27

- **Ângulo do rosto agora**: a mesma pessoa não aparece mais duas vezes quando o App perde o rosto por um instante
  e recomeça a acompanhar.

## 1.3.26

- A lista de quem está no cômodo tem o mesmo tamanho com o cômodo vazio e com uma pessoa: antes, sem a foto e sem
  a malha, a imagem de cômodo vazio tinha o dobro da altura e os cartões de baixo mudavam de lugar.

## 1.3.25

- Novo sensor **Ângulo do rosto agora** em cada cômodo: com **Medir ângulo do rosto** ligado, mostra quem está na
  imagem e se o rosto está de frente, virado ou de perfil, sem esperar a pessoa sair. Serve para testar a posição
  da câmera. O valor é arredondado de 5 em 5 graus e muda no máximo uma vez por segundo.

## 1.3.24

- Novo interruptor **Medir ângulo do rosto** em cada cômodo, desligado por padrão. Ligado, o log e os atributos
  do sensor **Passagens** mostram quantas medidas foram de frente (até 25 graus), viradas (25 a 50) ou de perfil
  (mais de 50). Serve para entender por que alguém não foi reconhecido.
- Só números: nenhuma imagem é guardada, e o reconhecimento não muda. Desligado, o modelo do ângulo não roda
  no reconhecimento.

## 1.3.23

- Quem passa andando é mais reconhecido: na média dos últimos quadros, os nítidos agora pesam mais que os
  borrados. Em teste com fotos e borrão simulado, com um quadro nítido em sete, o reconhecimento subiu de 40%
  para 72%.
- O peso maior só vale por 3 segundos, para o nome não ficar com outra pessoa que tome o lugar.
- O limite de semelhança e as regras para aprender não mudaram.

## 1.3.22

- A cópia feita por **Exportar galeria para o /share** é apagada sozinha depois de 24 horas, mesmo que o App
  reinicie nesse tempo. Ela tem os dados dos rostos e as fotos, e outros Apps leem essa pasta. O App só apaga
  o que ele mesmo copiou.
- Com a opção ligada, a exportação é feita uma vez, e não a cada início do App. Para exportar de novo, desligue
  a opção, reinicie, ligue e reinicie outra vez.
- Ao abrir, o App avisa no log se achar no `/share` uma cópia antiga da galeria, que ele não apaga.
- Disco cheio ou `/share` sem permissão ao exportar não impede mais o App de abrir.

## 1.3.21

- Interruptor novo em cada cômodo: **Confirmar pessoas**. Liga e desliga a pessoa confirmada só naquela câmera,
  na hora, sem reiniciar o App. O estado continua valendo depois de reiniciar. Começa ligado.
- A opção **Pessoa confirmada** do App continua valendo para todas as câmeras. Com ela desligada, o sensor
  mostra "Desligado nas opções do App", e o interruptor do cômodo não tem efeito.

## 1.3.20

- Sensores novos em cada cômodo: **Pessoa confirmada** e **Confiança da pessoa confirmada**. As regras são mais
  rigorosas que as do **Quem está**, que não muda. A pessoa precisa estar de frente em 5 quadros bons seguidos,
  com semelhança de 0,60 ou mais e prova de vida.
- A confiança é a menor semelhança desses quadros, de 0 a 100. Não é porcentagem de certeza. Os atributos
  trazem a prova de vida, o horário e a última confirmação desde que o App abriu.
- A pessoa continua confirmada enquanto o App a reconhecer, e por até 10 s depois. Uma foto ou tela no lugar
  dela derruba a confirmação. No infravermelho ninguém é confirmado.
- Opção **Pessoa confirmada** no App, ligada por padrão, para desligar isso e economizar processamento.

## 1.3.19

- Galeria conferida ao abrir. Uma amostra estragada no arquivo podia impedir o reconhecimento de todos, trocar
  pessoas ou não deixar o App abrir. Agora só ela sai, e as outras pessoas continuam. Quem ficaria sem nenhuma
  amostra volta da cópia de segurança. O arquivo original é guardado como `gallery.json.invalida-<data>`.
- A galeria passa a dizer qual modelo de reconhecimento gerou as amostras. Se um dia o modelo mudar, o App para
  e explica, em vez de comparar amostras que não se comparam. A galeria atual recebe essa informação sozinha,
  sem mudar nada nas amostras, e a versão anterior do App continua abrindo o arquivo.
- Disco cheio ou sem permissão não interrompe mais um cadastro no meio. A mesma visita podia ser cadastrada
  várias vezes seguidas. Agora entra uma vez, o App tenta gravar de novo a cada minuto e, no **Cadastrar
  pessoa**, avisa que ainda não gravou.

## 1.3.18

- Celular quase colado na câmera não passa mais por rosto de verdade. A prova de vida precisa ver o que há em
  volta do rosto; quando ele enche a imagem, o App agora recusa com `perto_demais`. Basta se afastar um pouco.
- A prova de vida vale para cada quadro da amostra, e não só para o último. Antes, quem mostrasse uma foto e
  entrasse na imagem logo depois podia deixar quadros da foto na amostra. Se aparecer foto ou tela, a
  contagem recomeça.
- Foto ou tela não abre mais a oferta de cadastro de pessoa nova, e a de um visitante não reabre a dele. Sem
  o modelo da prova de vida (sem internet na primeira vez), a oferta continua como antes.
- O sensor **Quem está** e o **Juntar amostras** não mudam, e nada disso vale no infravermelho.

## 1.3.17

- Foto ou tela não vira mais amostra. O App reconhecia a pessoa numa foto mostrada à câmera e podia guardar
  essa imagem no cadastro dela, como se fosse o rosto de verdade. Agora o aprendizado automático exige
  prova de vida (modelo MiniFASNet, baixado na primeira vez). O resumo de minuto mostra as recusas como
  `foto_ou_tela`.
- O sensor **Quem está** não muda: ele ainda mostra o nome de quem aparece numa foto. Continue sem usar o
  reconhecimento sozinho para abrir fechadura ou portão.
- Não vale para imagem em infravermelho, nem para o **Juntar amostras** e o cadastro de pessoa nova, que são
  comandados por você.

## 1.3.16

- Nome herdado passa a ter prazo. Com dois streams, quem ocupasse o lugar de uma pessoa reconhecida ficava
  com o nome dela, sem limite, enquanto o stream principal não achasse o rosto. Agora o nome vale por até
  10 s desde a última conferência, como já era com um stream só. Efeito colateral: quem ficar mais que
  isso com o rosto fora do alcance do principal deixa de ser contado, e sai do sensor **Quem está** depois
  do tempo de presença.
- Cada conjunto de amostras (luz normal e pouca luz) guarda até 45 por pessoa, em vez de 30. Em testes com
  fotos, isso reduziu quantas vezes a pessoa certa não é reconhecida. As amostras atuais continuam
  valendo, e os lugares novos são ocupados aos poucos, pelo aprendizado ou pelo **Juntar amostras**.
- Preparação, sem efeito no App: reconhecimento mais rigoroso ("pessoa confirmada"), com vários quadros
  seguidos, rosto de frente e prova de vida. Vem desligado e ainda não tem opção nem entidade no HA.

## 1.3.15

- Falta de imagem não conta mais como ausência. Com o vídeo congelado, ou logo depois de a câmera cair e
  voltar, o sensor **Quem está** podia mostrar "Ninguém" com gente no cômodo, só porque o rosto não
  aparecia antes da falha. Agora só um quadro novo pode dizer que alguém saiu: o tempo sem imagem é
  descontado da presença e a contagem regressiva para junto. Vale com um ou dois streams, inclusive
  quando só o principal fica sem imagem.
- Câmera que cai: quem estava no cômodo continua por até o tempo da presença, e então aparece
  **Sem câmera**, como antes. Quando a imagem volta, essas pessoas voltam ao sensor e saem depois do
  tempo que faltava, se não forem vistas.
- Com a câmera fora do ar, a lista mostra "Sem câmera", não mais que o cômodo está vazio.

## 1.3.14

- Análise que falha sempre não vira mais cômodo vazio. Se o reconhecimento de uma câmera desse erro em
  toda imagem, a presença acabava e o sensor **Quem está** mostrava "Ninguém", com a câmera conectada:
  uma automação podia apagar a luz com gente no cômodo. Agora, depois de 3 s de falha, ele mostra
  **Erro na análise**, o atributo novo `erro` diz o motivo e a contagem, a luz e a lista mostram o
  mesmo. Uma falha isolada não muda nada, as outras câmeras seguem normais e o estado volta sozinho,
  sem contar como ausência o tempo em que o App não conseguiu ver o cômodo.
- Câmera com dois streams: sem imagem do principal ninguém é reconhecido, e o sensor mostrava "Ninguém"
  com gente no cômodo. Agora mostra **Sem câmera** até a primeira imagem dele, ou se ele ficar aberto
  15 s sem mandar nenhuma.
- Lista ou malha facial que não pode ser desenhada não congela mais o sensor **Quem está**. Se a malha
  não carregar, a lista sai sem ela e o App tenta de novo a cada minuto.
- Vídeo que falha ao abrir quando o cômodo é ligado é tentado de novo a cada 10 s. Antes ficava em
  "Sem câmera" até desligar e ligar o interruptor.
- Botão que falha (cadastrar, renomear, trocar foto, juntar amostras) mostra o erro no painel. Antes
  ele só aparecia no log.
- Se uma automação sua compara o sensor com "Ninguém" pelo contrário ("diferente de Ninguém" = tem
  gente), lembre que "Erro na análise", como "Sem câmera" e "Desligado", também é diferente.
- Documentação: o App não detecta rosto falso (foto ou tela na frente da câmera). Não use o
  reconhecimento sozinho para abrir fechadura ou portão, nem para desarmar alarme.
- As bibliotecas passam a ter versão exata, as mesmas no App, no computador e nos testes.
- O motor foi dividido (luz, ritmo da detecção e vigia do stream principal em arquivos próprios) e os
  tipos do núcleo são conferidos a cada envio (mypy). Isso não muda o funcionamento.

## 1.3.13

- Nada muda no funcionamento do App: é uma arrumação do código. As funções grandes foram divididas e o
  que se repetia entre o App e o programa do computador agora é um código só. O App novo foi comparado
  com o da 1.3.12 com entradas aleatórias iguais, e as saídas foram idênticas.
- Os testes passaram de 213 para 322 e rodam no GitHub a cada envio, que exige pelo menos 90% de
  cobertura no App e no programa do computador (hoje 96% e 99%).
- Programa do computador: relógio do Windows que volta não para mais a análise nem o `eventos.csv`, e
  ao trocar de câmera a imagem da anterior sai da tela na hora.

## 1.3.12

- Achada a causa do stream principal que abria e não reconhecia ninguém: às vezes o ffmpeg só entrega
  imagem lisa (verde), no ritmo certo, e não se recupera. O App esperava 10 s e então aceitava a
  imagem verde como boa. Em dois dias de log foram 29 de 198 aberturas (15%), e nenhum rosto foi
  reconhecido nelas. Agora a imagem verde nunca é usada: depois de 5 s ele reabre o stream (10, 20 e
  40 s nas tentativas seguintes) e registra `Vídeo sem imagem, reconectando`, com a cor e as últimas
  mensagens do ffmpeg. Vale também para o stream que fica verde depois de aberto.
- Lente tampada (imagem lisa de verdade) continua aceita, depois de duas tentativas.
- Câmera que cai não deixa mais a última imagem valendo: quem aparecesse no mesmo lugar podia ser
  reconhecido pelo rosto de quem estava nela.
- As mensagens de erro do ffmpeg no log não são mais empurradas pelas linhas de cada imagem.

## 1.3.11

- Câmera com dois streams não perde mais a sincronia depois de 27,8 h ligada. O ffmpeg escreve o
  horário de cada imagem com só 6 algarismos: depois de 100 mil segundos ele passava a contar em
  segundos inteiros, o log mostrava atraso de até 1 s no secundário e cerca de 38% das tentativas
  de reconhecimento saíam como `sem_sincronia` (com 11,6 dias, o horário ficava inutilizável).
  Agora o App usa o contador inteiro do vídeo, que não perde precisão.
- Um erro não para mais o App inteiro. Falha numa câmera, disco cheio ou modelo da malha que não
  baixou vai para o log (`ERRO em ...`, no máximo uma vez por minuto cada) e o resto continua.
- Broker MQTT ou Supervisor fora do ar na partida: o App espera e conecta quando eles voltam.
  Antes ele encerrava. Conexão recusada pelo broker não aparece mais como `MQTT conectado`.
- Erro ao tratar um comando do HA não derruba mais a conexão MQTT. Antes o App seguia rodando, mas
  sem publicar nada nem receber comandos até ser reiniciado.
- Galeria com bytes inválidos é tratada como corrompida: fica guardada ao lado e a cópia de
  segurança é usada. Um `juntar_amostras.json` malformado é ignorado, com aviso no log.
- Câmera cujo ffmpeg não conseguiu abrir (por exemplo, falta de memória) é tentada de novo.
- Parar ou atualizar o App leva menos de 1 s (antes, 10 s e encerramento forçado) e grava a galeria
  antes de sair.
- Relógio do sistema que volta (acerto pela internet) não para mais a detecção nem o laço, e não
  estica os prazos do Juntar amostras e do Trocar foto. Relógio que adianta não tira mais os dois
  streams de sincronia.
- Foto guardada que ficou vazia ou pela metade (queda de energia) dá lugar à próxima aceitável, e
  a gravação da foto agora é feita de uma vez, como a da galeria.
- **Cadastrar pessoa** recusa `Desconhecido...` e `Visitante`, como o Renomear ID: com esses nomes
  a pessoa contava como desconhecida.
- Visitante juntado a alguém já cadastrado durante um Juntar amostras ou Trocar foto: o que estava
  em andamento segue nessa pessoa, em vez de se perder com o ID antigo.
- Senha de câmera com `/` não aparece mais no log. Mensagens com mais de 255 caracteres são
  cortadas, em vez de deixar o sensor sem estado.
- `requirements.txt` do programa do computador com as mesmas bibliotecas e versões do App.

## 1.3.10

- Câmera com dois streams cujo stream principal trava ao abrir volta a reconhecer sozinha. Se o
  recorte do principal não acha, por 30 s seguidos (pelo menos 40 quadros em sincronia e nenhum
  acerto), o rosto que o secundário vê com confiança alta, o App reabre o principal e registra no
  log `reabrindo o stream principal (...)`. Antes, o leitor podia ficar entregando imagens no
  ritmo certo mas sem servir (velhas ou estragadas): a sincronia e o vigia de quadros não
  percebiam, o log mostrava `recorte_sem_rosto` igual a `detecções` e ninguém era reconhecido
  até reiniciar o App.

## 1.3.9

- Câmera com dois streams que estava fora do ar quando o App abriu (por exemplo, trocou de IP)
  não fica mais parada depois que volta: o stream principal fica aberto até mandar a primeira
  imagem. Antes ele fechava sem ter recebido nada, e sem o tamanho dele o cômodo não analisava
  nenhum quadro (`quadros=0`), então não via o movimento nem o rosto que o reabriria. Só
  destravava com o sensor de movimento da câmera ou reiniciando o App.

## 1.3.8

- Quando a pessoa nova se parece com alguém cadastrado, o campo **Nome para cadastrar** já
  vem com o nome dele (só se estiver vazio). Se não for, é só trocar. Quando a oferta encerra,
  a sugestão sai do campo.
- Cadastro recusado (por exemplo, parecida com quem já tem cadastro completo e com foto ruim
  para conferir) agora aparece: a mensagem fica no status **Cadastro de rosto** por 1 minuto e
  vai para o log (`Cadastro de Fulana recusado: ...`). Antes o status da oferta escrevia por
  cima na volta seguinte e a recusa sumia sem aviso.

## 1.3.7

- Botão **Cancelar e voltar foto**, como o *Cancelar e descartar* do Juntar amostras: encerra a
  troca e volta a foto de antes (com a nota dela), mesmo se já veio uma nova.

## 1.3.6

- Botão **Parar Trocar foto**, como o do Juntar amostras: encerra antes do tempo. Fica a foto
  nova, se veio alguma aceitável; senão volta a anterior.

## 1.3.5

- **Câmera do Trocar foto**: só a câmera escolhida troca a foto durante o tempo (guardada em
  /data, como a do Juntar amostras). As outras câmeras seguem a regra normal para essa pessoa.
- O Trocar foto tem resultado próprio, **Trocar foto - resultado**, separado do Renomear.

## 1.3.4

- O botão **Trocar foto do ID** da 1.3.3 não fazia nada: o App não estava inscrito no tópico
  dele. Um teste agora confere que o App escuta todo comando que anuncia.
- A troca de foto passa a ter tempo: **Tempo do Trocar foto** (padrão 120 s, de 10 a 600,
  guardado em /data) e a contagem em **Tempo restante do Trocar foto**, como no Juntar
  amostras. Nesse tempo a primeira foto aceitável troca a atual (e uma melhor ainda a troca);
  sem nenhuma, volta a foto anterior. Andamento e resultado em **Edição de nomes**.

## 1.3.3

- Botão **Trocar foto do ID** (aba Gerenciamento, com o ID escolhido em **ID para editar**): a
  foto atual continua aparecendo até chegar a próxima aceitável, que a troca sozinha. Serve
  para foto ruim que o App não percebe, como uma mão gesticulando na frente do rosto (a
  conferência da 1.3.2 não pegou a foto que motivou a mudança). O resultado aparece em
  **Edição de nomes**.

## 1.3.2

- A foto do cadastro podia ficar com a mão na frente do rosto: a nota da foto não olhava o rosto
  coberto, e uma foto de perto e nítida com a mão na frente ganhava das fotos de frente (e só
  troca por outra 15% melhor, então não saía mais). Agora rosto coberto (mão, máscara) divide a
  nota da foto por 10, como os olhos fechados. O log da foto melhorada mostra `coberto N%`.
- Ao iniciar, o App confere as fotos guardadas: com o rosto coberto, a nota vai a zero. A foto
  continua aparecendo até chegar uma aceitável, que a troca sozinha (log `Foto de ... com o rosto
  coberto`).

## 1.3.1

- O aviso "Pessoa nova para cadastrar" chegava sem ninguém para cadastrar: em 05/12 veio duas
  vezes, e nas duas era uma pessoa já cadastrada vista de lado, com 3 e 0 amostras com
  qualidade. A oferta foi encerrada em 21 s na primeira e cancelada ("A pessoa nova era ...")
  na segunda; antes disso a lista do cômodo já mostrava ninguém. Agora a oferta e o aviso só
  aparecem quando a pessoa nova tem 8 amostras com qualidade, o mínimo para cadastrar. Antes
  disso o App junta as amostras em silêncio.

## 1.3.0

- A oferta de cadastro de pessoa nova não aparecia para quem só era visto de longe: na quinta
  (03/12) a diarista chegou às 8 amostras 28 vezes, mas a oferta ficou escondida em todas por
  falta de foto aceitável (melhor nota 0 a 70, mínimo 120). Agora a oferta aparece mesmo com
  foto ruim, com o aviso `foto ruim: confira quem é antes de cadastrar` (e `ATENÇÃO, parece
  Fulana` na frente quando ela se parece com alguém cadastrado). A foto ruim fica no cadastro
  até aparecer uma aceitável, que a troca sozinha.
- A nota da foto não zera mais com qualidade (eDifFIQA) abaixo de 0,40: fica um peso pequeno,
  então a foto continua ruim, mas a melhor das ruins vence as outras. Antes quase todas davam 0.
- Só entram no cadastro amostras com a qualidade mínima do aprendizado (0,35): rosto pequeno
  ou escuro tem ruído e deixaria o cadastro "genérico". O status mostra quantas têm qualidade
  (`24 amostras, 11 com qualidade`); com menos de 8, o cadastro é recusado e diz por quê.
- A pessoa nova sem nome no fim da oferta fica guardada como Visitante com foto ruim também
  (antes era descartada sem foto aceitável), se tiver 16 amostras com qualidade. Dá para dar o
  nome depois, sem ela presente, pelo **Renomear ID**.
- Com foto ruim, a pessoa nova não completa o cadastro de quem já tem cadastro completo (seria
  rosto duvidoso dessa pessoa).

## 1.2.3

- O *Juntar amostras* numa câmera fazia todas as câmeras reconhecerem de novo, em toda imagem,
  quem já estava reconhecido: com ele na Sala, o Escritório reconheceu 205 vezes em 205 imagens
  (`cadastro_guiado 205`) e a CPU do App foi a 139%. Agora só a câmera escolhida reconhece em toda
  imagem (ou todas, enquanto ele ainda não achou o rosto, quando nenhuma câmera foi escolhida).

## 1.2.2

- O infravermelho não era reconhecido: a conversão direta da imagem da placa de vídeo (nv12)
  para BGR no ffmpeg tingia a imagem (azul +2, vermelho -2), e a imagem cinza do infravermelho
  chegava com cor 2,0, acima do limite de 1,0. A Sala ficava em "Luz normal" com o infravermelho
  ligado. Agora a imagem passa por yuv420p antes de virar BGR e chega com a cor certa (0,0 no
  infravermelho).

## 1.2.1

- Uma pessoa nova em aberto (oferta de cadastro) fazia todas as câmeras reconhecerem de novo,
  em toda imagem, quem já estava reconhecido: com uma pessoa nova vista na Sala, o Escritório
  reconheceu 214 vezes em 214 imagens (`nao_acompanhou=(cadastro 214)`) e a CPU do App foi a
  176%. Agora quem já foi reconhecido continua só acompanhado, com a conferência a cada 2 s, que
  também cancela a oferta quando a pessoa nova era essa pessoa num quadro ruim. Só o *Juntar
  amostras do ID* reconhece em toda imagem (motivo `cadastro_guiado` no log).

## 1.2.0

- O vídeo das câmeras chegava ~3 s atrasado ao App. O filtro do ffmpeg que deixava só os quadros
  analisados (`fps`) segurava as imagens; medido pelo relógio na imagem contra o relógio da
  câmera, o principal da iM4 chegava ~3 s atrasado, e lido sem o filtro, menos de 1 s. Agora os
  quadros que sobram são descartados com `select`, que não segura nenhum: menos de 1,3 s,
  então o rosto é reconhecido e a malha aparece mais perto do momento real.
- Detecção ~40% mais rápida nas câmeras de rede: o detector recebe a imagem 16:9 inteira numa
  entrada retangular (640x384) em vez de quadrada (640x640), com os mesmos rostos achados.
- Um secundário já na proporção do principal (por exemplo 640x360) é usado como vem, sem esticar.
- Os vídeos do cômodo e o resumo de minuto passaram para o código comum, o mesmo do programa do
  computador, que agora roda exatamente o processamento do App para testar e otimizar fora do HA.

## 1.1.3

- A malha facial e o rosto da lista não somem nem ficam para trás com o stream principal
  atrasado. Desde a 1.0.1 eles só atualizavam com o principal em sincronia (até 0,6 s), e com o
  principal do Escritório atrasando 1 a 2 s em média a malha atualizava a cada ~3 s e sumia.
  Agora, com o principal atrasado ou fechado, usam o secundário, que está sempre em dia com o
  quadrado (um pouco menos de detalhe); em sincronia, continuam com o principal.
- A 1.1.1 resolveu os reconhecimentos repetidos com dois streams (a partir do segundo minuto
  depois de instalar, voltaram a ~26 por minuto, com ~35 só acompanhados).

## 1.1.2

- O log de minuto mostra por que um rosto já reconhecido não foi só acompanhado
  (`nao_acompanhou=`): sem trilha no lugar, várias trilhas, trilha não confirmada, hora de
  conferir de novo, tamanho diferente, cadastro em andamento. A 1.1.1 não resolveu os
  reconhecimentos repetidos com dois streams; isto mostra a causa real.

## 1.1.1

- Com dois streams, o rosto já reconhecido era reconhecido de novo a cada imagem em vez de só ser
  acompanhado (105 a 144 reconhecimentos por minuto com uma pessoa, CPU do App em ~100% de um
  núcleo). A trilha guardava a caixa achada no recorte do principal e comparava com a do
  secundário na imagem seguinte; com tamanhos diferentes, não reconhecia a trilha. Agora a trilha
  guarda sempre a caixa do secundário.

## 1.1.0

- Com dois streams (`detect_source`), o **stream principal só fica aberto quando precisa**: ele
  abre com movimento (sensor da câmera ou o detector do App no secundário), com um rosto visto,
  com alguém no cômodo ou durante cadastro e Juntar amostras, e fecha depois de 2 min sem nada
  disso. O secundário continua sempre aberto e vê tudo: o quadrado do painel não muda.
  - Com o cômodo parado, a câmera manda só o secundário (alivia o Wi-Fi dela) e o App não
    decodifica os 3 MP à toa.
  - Enquanto o principal abre (2 a 3 s), o rosto é acompanhado pelo secundário: quem já estava
    reconhecido segue com o nome; rosto novo espera o principal para ser reconhecido. O log de
    minuto mostra `sem_principal=`, e o log mostra cada abertura e fechamento do principal.
- Com dois streams, a luz do cômodo passa a ser medida no secundário (o que fica sempre aberto).
  A referência de luz se ajusta sozinha, como sempre.

## 1.0.4

- Com dois streams, o nome se perdia com o rosto virado: quando o recorte do principal não achava
  o rosto (principal atrasado ou rosto de lado), a trilha não era atualizada e, depois de 2 s,
  virava outra pessoa, que precisava ser reconhecida do zero. Agora a trilha continua viva pela
  posição do secundário e, se já estava reconhecida, segue com o nome, como era com um stream só.
- Fora de sincronia, o recorte do principal é tentado mesmo assim: ele só aceita o rosto que
  cobre a caixa do secundário, então serve sempre que a pessoa está no mesmo lugar.
  `sem_sincronia=` no log de minuto agora só conta, não impede o reconhecimento.

## 1.0.3

- A 1.0.2 não descartava as imagens vazias do começo da conexão: a checagem media a variação
  misturando os canais, e o verde puro (azul 0, verde ~135, vermelho 0) parecia variado. Agora
  ela olha cada canal e reconhece o verde vazio do decodificador, mesmo com pedaços da cena.

## 1.0.2

- O "Pouca luz" falso ao ligar ou reconectar continuava: as imagens verdes do começo da conexão
  duram até a primeira imagem-chave do stream, mais que as 5 descartadas na 1.0.1. Agora são
  descartadas as imagens de uma cor só no começo de cada conexão (até 10 s).

## 1.0.1

- Lista e malha facial não recortam mais o rosto no lugar errado: com o stream principal atrasado
  (picos da rede da câmera), a caixa do rosto (do secundário) e a imagem do principal eram de
  momentos diferentes. Agora a lista e a malha ficam na última imagem em sincronia; o quadrado do
  vídeo continua acompanhando o rosto normalmente.
- As 5 primeiras imagens de cada conexão com a câmera são descartadas: vinham verdes ou cinza e
  davam "Pouca luz" falso por alguns segundos ao ligar ou reconectar.
- O App ganhou ícone e logo na lista de Apps do HA.

## 1.0.0

Primeira versão estável: o App lê as câmeras direto (sem conversão do go2rtc), decodificando na
placa de vídeo, e pode separar a detecção do reconhecimento em dois streams da mesma câmera.

- Nova opção por câmera, `detect_source`: o **stream secundário** (na iM4, `subtype=1`, 640x480).
  - Nele o App acha e acompanha os rostos, mede o movimento e desenha o quadrado do painel. Ele é
    leve e chega sem atraso, então o quadrado anda junto com o vídeo (que também usa o secundário).
  - O stream principal (`source`) fica só para o reconhecimento: a caixa do rosto é levada para o
    principal, o rosto é achado de novo só num recorte em volta dela (detector de 320 px, barato) e
    o reconhecimento, a malha, a foto e as medidas de luz do rosto usam o detalhe dos 3 MP.
  - O secundário é esticado para a proporção do principal antes de detectar (a iM4 manda a imagem
    16:9 inteira achatada em 640x480).
  - Os dois streams são casados pelo horário de cada imagem. Se o principal ficar mais de 0,6 s
    para trás (a rede da câmera tem picos de 1 a 3 s), o quadrado aparece, mas o reconhecimento
    espera a próxima imagem em sincronia. O log de minuto mostra `sem_sincronia=` e
    `recorte_sem_rosto=`, e o `[Atraso do vídeo 1 min]` passa a mostrar os dois streams.
  - Sem a opção, a câmera funciona como antes, com um stream só.

## 0.29.0

- Mede o atraso do vídeo de cada câmera: o ffmpeg informa o horário de cada imagem no vídeo, e o
  App compara com a hora em que ela chegou. A cada minuto o log mostra `[Atraso do vídeo 1 min]`
  com o atraso médio e o máximo, em relação à imagem que chegou mais rápido desde a conexão.
  Serve para saber quanto o stream principal fica para trás (rede da câmera) antes de separar a
  detecção (stream secundário) do reconhecimento (stream principal).

## 0.28.4

- A placa de vídeo também reduz a imagem para 1920, e só a imagem pronta vem para o processador.
  Na 0.28.2 e 0.28.3, a imagem inteira de 3 MP vinha para a memória e era reduzida no processador:
  o ffmpeg gastava quase um núcleo inteiro por câmera (97% no Escritório).
- O App escolhe sozinho o driver que reduz: no J4125, o i965 (o iHD, padrão, só decodifica). Sem
  nenhum que reduza, ou se falhar, reduz no processador como antes, com aviso no log.

## 0.28.3

- Diagnóstico da CPU com a câmera lida direto: a cada minuto, o log mostra quanto o App (Python) e o
  ffmpeg de cada câmera gastaram (`[CPU 1 min, % de um núcleo]`). Ao iniciar, mostra o que cada
  driver da placa de vídeo aceita (decodificar HEVC e H.264, redimensionar).
- A senha nunca aparece no log, mesmo com `@` escrito sem o código `%40`.
- O log diz "ffmpeg decodificando na placa de vídeo" (antes, "no placa de vídeo").

## 0.28.2

- A placa de vídeo só decodifica a câmera (a parte pesada); a redução da imagem para 1920 passa
  para o processador, já com só os quadros que o App usa. Na 0.28.0 e 0.28.1 a redução também era
  na placa de vídeo, mas o driver do J4125 recusa ("the requested VAProfile is not supported"), e
  o App caía para decodificar tudo no processador.

## 0.28.1

- Quando a placa de vídeo não consegue decodificar a câmera, o log mostra as últimas mensagens do
  ffmpeg (com a senha escondida), e não só a última ("Conversion failed!"), que não diz o motivo.

## 0.28.0

- O App lê as câmeras RTSP com o ffmpeg, decodificando na **placa de vídeo** do servidor (VAAPI),
  e pode ler a câmera **direto**, sem passar pelo go2rtc. O ffmpeg reduz a imagem para até 1920
  de largura e fica só com os quadros que o App analisa, entregando as imagens prontas.
  - Motivo: o stream que o go2rtc convertia para 5 quadros por segundo chegava ao App uns 3 s
    atrasado (o vídeo do painel não). Por isso o quadrado no rosto ficava para trás da pessoa.
    Sem a conversão intermediária, o App vê a mesma imagem do painel.
  - Com o stream principal da câmera (HEVC de 3 MP a 30 quadros) decodificado só no processador,
    a CPU do App ia de ~20% para mais de 50%; na placa de vídeo, o trabalho pesado sai dele.
  - Se a placa de vídeo falhar, o ffmpeg usa o processador, com aviso no log.
  - A senha da URL da câmera nunca aparece no log.
- O App passa a pedir acesso à placa de vídeo (`/dev/dri/renderD128`).

## 0.27.1

- **Rostos no vídeo** é publicado de novo ao ligar ou desligar o interruptor e quando o HA
  reinicia. Antes, sem mudança nas caixas, o sensor podia ficar com o valor antigo e mostrar um
  quadrado velho.

## 0.27.0

- Novo interruptor por cômodo **Marcar rostos no vídeo** (`switch.marcar_rostos_no_video_sala`,
  começa desligado, como a malha). Ligado, o painel desenha um quadrado sobre cada rosto que
  aparece no vídeo da câmera, mesmo sem nome ou borrado.
  - Só aponta onde há rosto: usa a caixa que o detector já acha, com a mesma confiança mínima e o
    mesmo tamanho mínimo de sempre. Nada de detecção nova nem de reconhecimento a mais.
  - O App não gera vídeo: publica só as caixas, em % da imagem, no sensor novo **Rostos no vídeo**
    (`sensor.rostos_no_video_sala`: a quantidade no estado e as caixas no atributo `rostos`). Quem
    desenha é o painel, por cima do vídeo que já vem da câmera.
  - Publica a cada detecção, só quando as caixas mudam e só com o interruptor ligado.
  - O rosto ignorado (o que nunca parece rosto de gente) não ganha quadrado.

## 0.26.0

- Usa o sensor de movimento da própria câmera, quando ela tem um no HA (ex.: Motion Alarm da
  integração ONVIF). Nova opção por câmera, `motion_entity`, com a entidade. Serve qualquer marca;
  sem a opção, a câmera segue como antes.
  - **Acelera:** quando o sensor liga, a busca por rostos passa para todo quadro na hora, mesmo com
    pouca mudança na imagem. O detector da câmera é mais sensível que o do App (que pede 4% da
    imagem): pega quem vem rápido do fundo do corredor, ainda pequeno, antes de chegar perto.
  - **Economiza:** com ninguém no cômodo, o sensor desligado há 5 s e nada mudando na imagem, procura
    rostos a cada 2,5 s em vez de 0,5 s (nova opção `quiet_interval`). Basta um dos dois detectores,
    o da câmera ou o do App, ver movimento para voltar ao normal.
  - Se o sensor fica indisponível, a câmera volta ao comportamento de antes.
  - O log de minuto mostra `movimento_camera` (quantas vezes o sensor ligou) e `economia` (quadros no
    ritmo econômico).
- O App passa a pedir acesso à API do HA (`homeassistant_api`), para ler esses sensores.

## 0.25.7

- *Juntar amostras - resultado* não fica mais "unknown". O HA recusa estado com mais de 255
  caracteres, e o resultado com as etapas de cada luz passava disso. Agora o estado é um resumo que
  cabe, e o texto inteiro vai no atributo `texto` (o painel mostra esse).
- O log do Juntar amostras não repete mais o nome da pessoa.

## 0.25.6

- Juntar amostras guarda cada rosto na gaveta da luz em que ele foi visto. Antes, a captura toda ia
  para *luz normal* ou toda para *pouca luz*, pela maioria: numa captura de 57 rostos na parte clara
  da sala e 43 no corredor escuro, tudo foi para luz normal. Uma luz com menos de 2 rostos não é
  guardada.
- O resultado mostra cada etapa, para cada luz. Ex.: "80 rostos bons. Luz normal: 45 rostos → 9
  variados (os outros eram quase iguais) → 8 novos (1 já existia): +8 amostras, no lugar de 8 antigas
  parecidas (limite de 30)". Durante a captura, avisa que no fim entram até 15 amostras variadas.
- A referência de brilho do rosto é de cada pessoa **em cada câmera**: cada câmera tem a sua exposição
  e o seu ângulo (de lado no Escritório, o rosto fica em 55 a 65; na Sala, com boa luz, em 76 a 89).
  Ela só decide a gaveta das amostras novas; as amostras continuam valendo para reconhecer em todas
  as câmeras. A referência antiga, misturada, é descartada e se forma de novo em cada câmera.

## 0.25.5

- Juntar amostras não perde a pessoa quando a trilha dela some. Antes só valia a trilha do primeiro
  rosto: se ela se perdia (a câmera girou, a pessoa virou o rosto ou saiu do quadro), nada mais
  entrava, mesmo com a pessoa reconhecida em trilhas novas. Num teste de 2 minutos, a primeira trilha
  durou 10 s e o resultado foi "só 1 rosto bom". Agora:
  - qualquer trilha reconhecida como a própria pessoa conta;
  - se a trilha da pessoa fica 3 s sem aparecer, o próximo rosto bom sozinho na imagem vira a
    trilha, como no começo (para quem ainda não é reconhecido).
  Continuam valendo: só a câmera escolhida, só quadros com um rosto, nunca um rosto reconhecido como
  outra pessoa, e no fim saem os rostos que destoam da média.
- O tempo que falta ganhou um sensor próprio, *Tempo restante do Juntar amostras* ("43 s"), e o
  resultado ficou curto ("12 rostos bons até agora"), sem cortar na tela do celular.

## 0.25.4

- Completa a 0.25.3: logo ao ligar, quando ainda não tinha ID escolhido, o App publicava uma escolha
  vazia e apagava a que o HA guardava antes de conseguir lê-la. Agora só limpa a escolha quando o ID
  escolhido sai da galeria.

## 0.25.3

- Depois de reiniciar, o App volta a usar o ID que a lista *ID para editar* continua mostrando no HA.
  Antes, a escolha ficava só na memória: depois de uma atualização, a lista mostrava o ID, mas Juntar
  amostras e Renomear respondiam "Escolha um ID na lista", e era preciso escolher outro ID e voltar.
  Um ID que não existe mais na galeria não é usado.

## 0.25.2

- Nomes dos botões do Juntar amostras iguais aos do painel: *Parar e guardar amostras* e *Cancelar e
  descartar amostras*. Os `entity_id` sugeridos, que só valem para entidade nova, ficam sem o "e":
  `button.reconhecimento_facial_parar_guardar_amostras` e
  `button.reconhecimento_facial_cancelar_descartar_amostras`.

## 0.25.1

- Juntar amostras ganhou o botão *Parar e guardar Juntar amostras*: termina antes do tempo e guarda o que
  já foi juntado. O *Cancelar Juntar amostras* continua descartando tudo, e agora diz quantos rostos
  jogou fora. Antes só existia o Cancelar, e quem queria só encurtar o tempo perdia as amostras.
- A contagem do Juntar amostras desce de segundo em segundo ("faltam 43 s"), em vez de 5 em 5.

## 0.25.0

- A amostra aprendida vai para *luz normal* ou *pouca luz* pela luz no **rosto**, e não mais pelo
  cômodo inteiro:
  - no infravermelho, continua sempre *pouca luz*;
  - com cor, é *pouca luz* quando o brilho do rosto fica abaixo de 60% do brilho típico do rosto
    da própria pessoa com boa luz. A referência é de cada pessoa, então o tom de pele não conta;
  - a referência de cada pessoa é aprendida sozinha: brilho do rosto nos quadros bons em que ela foi
    reconhecida, com cor (os 300 mais recentes, valor que só 25% passam). Fica na galeria;
  - enquanto a pessoa não tem 30 quadros guardados, e para pessoa nova ou visitante, vale a luz do
    cômodo, como antes.
- O Juntar amostras usa a mesma regra.
- Para comparar as duas ideias, o log mostra em cada passagem a luz do cômodo e a luz pelo rosto
  (`pelo_rosto`), e cada amostra aprendida diz como foi decidida (ex.: `aprendeu (pouca luz pelo
  rosto; cômodo: Luz normal)`).
- A diferença entre os lados do rosto passa a ser medida só nos quadros com o rosto de frente. De
  lado, um dos lados quase não aparece, e a medida mostrava o ângulo, não a luz. Cada passagem diz
  quantos quadros estavam de frente (`de_frente`).

## 0.24.0

- Cada passagem registra a luz no próprio rosto, sem mudar o comportamento ainda. O campo `luz_rosto`
  no sensor de passagens e o fim da linha no log trazem:
  - `brilho`: média dentro do rosto;
  - `lados`: diferença entre o lado esquerdo e o direito (divididos pelo nariz), como fração do
    brilho. Luz de um lado só, como a de um monitor, dá valor alto;
  - `contraste`: desvio padrão sobre o brilho;
  - `qualidade`: nota eDifFIQA, no máximo uma a cada 2 s por rosto (~15 ms cada);
  - `luz`: a luz do cômodo na maior parte da passagem.
- Os dois relativos (`lados` e `contraste`) não dependem do tom de pele. A ideia é separar as amostras
  pela luz no rosto, e não no cômodo inteiro: na manhã de 02/12, com o amanhecer e os monitores, o
  cômodo parecia claro (87% da referência) e o rosto também (138 a 165), mas o reconhecimento caiu
  para 52%. O infravermelho continua sendo decidido pela imagem inteira (sem cor).

## 0.23.1

- Referência de luz: o pico de cada dia passa a ser o valor que só 25% dos minutos com cor passam
  (antes 10%). A câmera que segue o movimento pode passar 1 ou 2 horas virada para a janela ou a
  varanda com sol, e isso inflava o pico, deixando o cômodo normal com cara de escuro. A noite
  continua fora. Simulado com o dia 01/12: Sala 181 (antes 184), Escritório 144 (antes 148), e
  nenhum minuto de pouca luz entre 9h e 18h nas duas. Os limites de 60% e 70% ficam iguais.

## 0.23.0

- Pouca luz com limite dinâmico, aprendido por câmera:
  - Cada câmera guarda a parte clara do quadro (`brilho_claro`) de cada minuto com cor.
  - O pico de cada dia é o valor que só 10% dos minutos passam. A referência de dia é a mediana
    dos picos dos últimos 5 dias: um dia de sol forte ou muito nublado sozinho não muda a régua.
  - Passa para *Pouca luz* abaixo de 60% da referência e volta para *Luz normal* acima de 70%.
    O infravermelho continua sendo detectado pela falta de cor.
- Antes valia a média do quadro entre 95 e 105, a mesma para todas as câmeras. No Escritório a
  média fica entre 100 e 109 o dia inteiro, e o sensor alternava a cada poucos minutos.
- A referência fica em /data/light_reference.json e vale depois de reiniciar. Enquanto nenhum dia
  tem 30 minutos medidos, vale a regra antiga. O log de minuto mostra a `referencia`.

## 0.22.0

- Juntar amostras (cadastro guiado) ganhou três controles no HA:
  - *Tempo do Juntar amostras*: de 10 a 180 s (padrão 30). O teto de amostras cresce junto com
    o tempo. Fica salvo entre reinícios.
  - *Câmera do Juntar amostras*: só a câmera escolhida conta. Antes valia a primeira câmera em
    que aparecesse um rosto sozinho, e uma pessoa desconhecida em outro cômodo podia entrar no
    lugar de quem está sendo cadastrado. Também fica salva.
  - *Cancelar Juntar amostras*: para na hora e descarta o que foi juntado.

## 0.21.2

- O log de cada minuto mostra mais duas medidas de luz, sem mudar o comportamento ainda:
  `brilho_claro` (o brilho que só os 25% de pixels mais claros passam, estejam onde estiverem) e
  `brilho_rosto` (brilho médio dentro dos rostos analisados; `-` sem rosto no minuto). A média do
  quadro inteiro mistura partes com luz diferente: na Sala, com o corredor apagado ocupando metade
  da imagem, ela dava ~94 (pouca luz) com o resto da sala bem clara (~156). Os valores de dia e de
  noite vão servir para trocar a média por essas medidas.

## 0.21.1

- Pouca luz com histerese: passa para *Pouca luz* só com brilho abaixo de 95 e volta para *Luz
  normal* só acima de 105; no meio, fica como estava. Com a luz da manhã o Escritório ficava em
  volta de 100 (98 a 103) e o sensor de luz trocava a cada poucos segundos; as amostras também
  alternavam de conjunto.

## 0.21.0

- Cômodos com o mesmo identificador no HA são recusados. O nome do cômodo vira o identificador
  das entidades (sem acentos, `_` no lugar de espaço e pontuação), e nomes diferentes podiam dar
  o mesmo: "Sala 1" e "Sala-1", "Escritório" e "Escritorio", ou "Sala Luz" junto com "Sala"
  (entidade "Luz na Sala"). As entidades de um cômodo sumiam ou se misturavam com as do outro, e
  os comandos só valiam para o primeiro. Agora o cômodo que colidiria (ou sem letras ou números
  latinos) é ignorado, com o motivo no log; os demais funcionam normalmente.
- Nomes ficam sempre em uma linha: quebra de linha, tabulação e outros caracteres de controle
  viram espaço no cadastro, no Renomear, na opção "Renomear IDs" e ao ler a galeria.
- Programa do computador: o `eventos.csv` é escrito com o módulo csv. Um nome com `;`, aspas ou
  quebra de linha sai entre aspas e não desloca mais as colunas; as linhas comuns não mudam.
- O log não derruba mais o programa quando o console não consegue mostrar algum caractere de um
  nome (ex.: emoji no console do Windows): o caractere vira "?" só no log.

## 0.20.3

- O sensor *Passagens* não fica mais indisponível quando o App reinicia (atualização, troca de
  opção): a última passagem continua valendo. Antes, cada reinício gerava no histórico uma linha
  repetida ("Indisponível -> última passagem"), que parecia uma passagem nova.

## 0.20.2

- Lista só com nome e ID (foto do cadastro e malha desligadas) em faixas baixas, com a cor da
  pessoa numa barra à esquerda: ocupa menos da metade da altura de antes, com o texto do mesmo
  tamanho.

## 0.20.1

- Com a foto do cadastro desligada (e a malha desligada), a lista ficava mais estreita e o cartão
  do HA a ampliava: nome e ID apareciam enormes. Agora o nome e o ID ocupam o lugar da foto e a
  lista mantém o mesmo tamanho de antes.

## 0.20.0

- Interruptor **Foto do cadastro** em cada cômodo (`switch.foto_do_cadastro_sala`, ligado por
  padrão). Desligado, a lista de quem está no cômodo mostra só nome e ID, sem a foto do
  cadastro. Não muda a malha: com a malha ligada, a primeira coluna mostra só o rosto ao vivo de
  quem está na imagem (vazia para quem está fora de vista). A escolha fica salva entre reinícios.

## 0.19.0

- Sensor **Luz na Sala** / **Luz no Escritório** (um por cômodo): *Luz normal*, *Pouca luz*
  (imagem colorida, mas escura) ou *Infravermelho* (imagem sem cor). Só muda depois de 10 s com a
  mesma luz (tentativas rápidas da câmera de sair do infravermelho não contam); o histórico do HA
  guarda a hora de cada troca, e o log do App registra cada uma com a cor e o brilho. Com o
  reconhecimento desligado, o sensor fica *Desligado*.

## 0.18.3

- O conjunto "baixa luz" passa a se chamar **pouca luz** nos textos (resultado do Juntar
  amostras, log e documentação). No log de cada minuto, `baixa_luz=` virou `pouca_luz=`.
- A lista de cadastrados (sensor *Pessoas cadastradas*) informa as amostras de cada conjunto
  (`amostras_luz_normal` e `amostras_pouca_luz`), para o painel mostrar uma coluna para cada.

## 0.18.2

- O andamento e o resultado do *Juntar amostras do ID* (cadastro guiado) têm um sensor próprio,
  *Juntar amostras - resultado* (`sensor.reconhecimento_facial_juntar_amostras_resultado`). Antes
  apareciam no mesmo sensor do Renomear (*Edição de nomes*), e um resultado apagava o outro.

## 0.18.1

- Baixa luz passa a valer para imagem com brilho médio abaixo de 100 (antes 85). O Escritório só
  com a luz dos monitores (brilho 85 a 96) era tratado como luz normal, mas ali o rosto escuro e
  iluminado de lado não era reconhecido com certeza. O Escritório com a luz acesa (~113) continua
  sendo luz normal.

## 0.18.0

- Amostras em dois conjuntos, cada um com até 30 por pessoa: **luz normal** e **baixa luz**
  (imagem escura ou câmera no infravermelho). Para o reconhecimento, a mesma pessoa no escuro é
  quase outra pessoa; agora as amostras de uma luz nunca tiram o lugar das da outra. O
  aprendizado, o cadastro guiado e o cadastro de pessoa nova guardam cada amostra no conjunto
  da luz em que ela foi vista; o reconhecimento compara com os dois.
- Cheio um conjunto, sai a amostra mais parecida com outra que fica, e não a mais antiga. A
  amostra do cadastro original nunca sai. Antes, um cadastro guiado no escuro apagava as
  amostras mais antigas, inclusive a do cadastro.
- Amostras perdidas podem voltar de um backup: a galeria antiga posta em
  `/share/reconhecimento_facial/juntar_amostras.json` é juntada aos IDs atuais na próxima vez
  que o App inicia (uma vez só; o arquivo ganha o final `.juntado`). As atuais que não se
  parecem com nenhuma do backup passam para o conjunto de baixa luz.
- O resumo de cada minuto no log mostra a cor e o brilho médio da imagem e quantos quadros
  foram de baixa luz (`cor=`, `brilho=`, `baixa_luz=`). A lista de cadastrados no painel conta
  as amostras de baixa luz à parte.

## 0.17.0

- Menos processamento com alguém parado na frente da câmera (ex.: trabalhando no Escritório):
  - quem já foi reconhecido com certeza só é reconhecido de novo a cada 2 s; entre uma
    conferência e outra o App só acompanha a posição do rosto. Rosto novo, ou outro rosto
    passando na frente (tamanho bem diferente), é reconhecido na hora;
  - com todos na imagem já reconhecidos e nada se mexendo há 2 s, a detecção cai de 4 para 1
    vez por segundo; qualquer movimento volta ao ritmo normal na hora.
- O resumo de cada minuto no log mostra quantos rostos foram só acompanhados (`acompanhados=`).

## 0.16.1

- A lista de quem está no cômodo ficava em branco no painel quando o cartão era aberto depois
  do último envio (painel aberto com alguém parado no cômodo, ou reconhecimento religado): o
  cartão "ao vivo" do HA só desenha uma imagem quando chega a seguinte. Com alguém na lista, a
  imagem agora é reenviada a cada 5 s.

## 0.16.0

- OpenVINO retirado: a imagem volta a ser a da 0.14.3 (sem o OpenVINO, sem o driver OpenCL da
  Intel e sem acesso ao vídeo integrado), e as opções `accelerator` e `benchmark_accelerators`
  saem. Resultado do teste no J4125: o OpenVINO na CPU ficou só ~5% mais rápido, e no vídeo
  integrado (UHD 600) os modelos davam resultado errado (mais de 100 rostos falsos e
  reconhecimento inválido) gastando mais CPU que a própria CPU.

## 0.15.5

- O benchmark usa a foto de um cadastrado (só em memória) para conferir se cada acelerador
  acha o mesmo rosto e o mesmo embedding que a CPU, avisa quando o embedding sai inválido e
  mostra também o tempo de CPU gasto por inferência.

## 0.15.4

- Driver OpenCL da Intel trocado pela linha "legacy1" 24.35 (a última com suporte ao vídeo
  integrado Gen9 do J4125). O do Debian 12 (22.43) era antigo demais para o OpenVINO 2025 e o
  `openvino_gpu` falhava com o erro -14 da GPU.

## 0.15.3

- O benchmark mostra a mensagem de erro inteira do acelerador.

## 0.15.2

- O benchmark mostra o fim da mensagem de erro do acelerador, onde fica o motivo.

## 0.15.1

- O benchmark mostra os dispositivos que o OpenVINO enxerga e o erro original quando um
  acelerador falha (o `openvino_gpu` falhou sem dizer o motivo).

## 0.15.0

- Teste do OpenVINO: a imagem do App passa a trazer o onnxruntime com OpenVINO e o driver
  OpenCL da Intel, e o App ganha acesso ao vídeo integrado (`/dev/dri/renderD128`).
- Opção **accelerator**: `cpu` (padrão, igual a antes), `openvino_cpu` ou `openvino_gpu`
  (detector e reconhecimento no vídeo integrado). Se o acelerador falhar, o App avisa no log
  e usa a CPU.
- Opção **benchmark_accelerators**: ao iniciar, mede o detector e o reconhecimento em cada
  acelerador (com uma imagem sintética, nenhuma captura) e mostra no log o tempo de cada um e
  se o resultado é igual ao da CPU.

## 0.14.3

- Os interruptores dos cômodos voltam a ficar sempre disponíveis com o geral desligado
  ("indisponível" parecia erro da integração). Eles continuam guardando o estado; quem mostra
  que estão pausados é o painel.

## 0.14.2

- Com o interruptor geral desligado, os interruptores "Reconhecimento" de cada cômodo ficam
  indisponíveis (cinza, sem clique) em vez de continuarem mostrando "ligado". Eles guardam o
  estado: ao religar o geral, cada cômodo volta como estava.

## 0.14.1

- O interruptor geral não aparecia: ele tinha o mesmo identificador do interruptor da Sala
  (o primeiro cômodo) e tomava o lugar dele no HA. Agora os dois existem separados.

## 0.14.0

- Interruptor **Reconhecimento** por cômodo ("Reconhecimento da Sala", "Reconhecimento do
  Escritório"): desligado, o App fecha o vídeo daquela câmera, sem gastar processamento nem
  conversão no go2rtc. Quem estava no cômodo sai na hora (a passagem em andamento é
  encerrada) e o sensor "Quem está" fica em "Desligado".
- Interruptor geral **Reconhecimento facial (todas as câmeras)**: desligado, nenhuma câmera é
  processada; ao religar, cada cômodo segue o próprio interruptor.
- Os interruptores continuam como foram deixados depois de reiniciar o App.

## 0.13.0

- Rosto ignorado: um rosto que passa 20 quadros sempre ruim (pequeno, borrado ou de lado) e
  nunca chega a 0,30 de semelhança com ninguém, como um bicho deitado na poltrona, deixa de
  ser reconhecido (só é conferido a cada 3 s), não mantém a detecção acelerada, não vira
  passagem e não aparece na lista da malha. Rosto bom ou parecido com alguém volta ao normal
  na hora. O lugar fica marcado por 2 min, para o mesmo rosto já começar ignorado.
- O log mostra quando um rosto passa a ser ignorado (tamanho e posição) e quando volta, e o
  resumo de cada minuto conta os quadros ignorados.

## 0.12.5

- A pessoa nova ainda sem foto boa não entra mais na lista (ficava entrando e saindo como
  "Desconhecido, sem foto, fora de vista"). Ela só aparece quando a oferta de cadastro abre;
  com a malha ligada, o rosto dela aparece ao vivo como os outros rostos sem nome.
- Lista vazia com o sensor em "Desconhecido" mostra "Ninguém reconhecido" em vez de "Sala vazia".

## 0.12.4

- A oferta de cadastro sem foto boa (que sugere "se for, digite o nome para completar o
  cadastro") só abre quando a pessoa parecida tem cadastro fraco, como planejado na 0.9.0.
  Antes abria para qualquer cadastrado parecido a partir de 0,3, e alguém já bem cadastrado,
  visto de lado, virava "Pessoa nova" sem foto, com o risco de juntar rostos duvidosos no ID
  dele se o nome fosse digitado.
- Quando a oferta abre sem foto (cadastro fraco), o quadro ao lado de "Quem é esta pessoa?"
  diz "Ainda sem foto boa" em vez de "Nenhuma pessoa nova".

## 0.12.3

- Com a malha ligada, a primeira coluna da lista mostra o rosto ao vivo de quem está na
  imagem (quem está fora de vista continua com a foto do cadastro). Com a malha desligada,
  continua a foto do cadastro, o nome e o ID.

## 0.12.2

- Na lista, quem ainda não tem foto boa para cadastrar aparece como "Desconhecido (ainda sem
  foto boa para cadastrar)". "Pessoa nova (digite o nome abaixo para cadastrar)" só aparece
  quando a oferta abre e o campo do nome está no painel.

## 0.12.1

- A lista e o rosto da pessoa nova aparecem na hora no cartão ao vivo do HA. Ele mostra as
  imagens como MJPEG, e o navegador só desenha uma imagem quando chega a seguinte; agora cada
  imagem ganha uma cópia 1 s depois. Era por isso que a malha não sumia ao desligar e a lista
  ficava com dados velhos (e, antes, só uma das fotos aparecia).
- Com a malha desligada, a linha mostra só a foto do cadastro, o nome e o ID. A situação
  ("na imagem agora", "fora de vista") fica junto com a malha.

## 0.12.0

- A imagem de quem está no cômodo virou uma lista: uma linha por pessoa com a foto, o nome,
  o ID e se ela está na imagem agora ou fora de vista. Antes as fotos ficavam lado a lado e
  a lista com nomes só aparecia na malha.
- O interruptor **Malha facial** agora só liga ou desliga a coluna da malha na mesma lista
  (rosto ao vivo, malha, semelhança e tamanho do rosto). Com ela ligada, rostos ainda sem nome
  também aparecem. A entidade separada *Imagem da malha* foi removida.

## 0.11.0

- Nova opção **Qualidade mínima para aprender** (`learn_min_quality`), com padrão 0,35 (antes
  fixo em 0,5). Rostos pequenos, longe da câmera, tinham nota de qualidade baixa e nunca
  viravam amostra, mesmo reconhecidos com segurança. A trava contra misturar pessoas continua
  sendo a semelhança mínima para aprender (0,6).
- O motivo da recusa pelo filtro mostra a nota e o mínimo (`filtro (qualidade 0.40, mínimo 0.35)`).

## 0.10.0

- Cadastro guiado: o botão **Juntar amostras do ID** junta, por 30 s, os rostos bons de quem
  está sozinho na frente da câmera no ID escolhido em *ID para editar*. Serve para completar
  um cadastro fraco quando a pessoa não chega a virar "pessoa nova". O andamento aparece em
  *Edição de nomes* e na passagem.

## 0.9.0

- Novo sensor **Passagens na Sala** (um por cômodo): cada rosto que sai de vista vira uma
  linha no histórico com quem era ou por que não foi reconhecido (rosto de lado ou pequeno,
  parecido com alguém sem certeza, incerto entre duas pessoas, pessoa nova sem foto), a
  semelhança com cada pessoa cadastrada e, nos atributos, quadros, tamanho do rosto, notas
  de foto e o que houve com o aprendizado. Só texto, nenhuma imagem.
- Cadastro fraco (menos de 3 amostras) pode ser completado pela câmera: quem se parece com
  essa pessoa junta amostras como pessoa nova, a oferta aparece mesmo sem foto boa na hora
  (a do cadastro serve) e o status sugere o nome. Com o nome digitado, as amostras vão para
  o ID que já existe.
- O log de cada minuto mostra por que o aprendizado foi recusado. Antes, recusas por
  semelhança baixa ou amostra repetida não eram contadas.

## 0.8.5

- A lista de cadastrados (atributo `ultimo_reconhecimento` do sensor *Pessoas cadastradas*)
  mostra quando e em qual cômodo cada pessoa foi reconhecida pela última vez. Fica gravado
  na galeria e é atualizado na lista a cada minuto.

## 0.8.4

- A oferta de cadastro de pessoa nova não tem mais prazo: fica até aparecer outra pessoa
  (conhecida ou não) depois que a pessoa nova saiu de vista. Dá para cadastrar quem passou
  sem ninguém ver na hora; o status mostra o horário em que ela foi vista.
- Quem já estava no cômodo junto com a pessoa nova não encerra a oferta.
- Quando outra pessoa nova toma o lugar, a anterior fica guardada como Visitante.
- A opção *Tempo da oferta de cadastro* foi removida.

## 0.8.3

- Nomes dos dispositivos mais claros: "Reconhecimento Facial - Cadastro e galeria" (cadastro,
  galeria e troca de nomes) e "Reconhecimento Facial - <cômodo>" (um por câmera). Os IDs das
  entidades não mudam.

## 0.8.2

- A oferta de cadastro de pessoa nova só aparece quando já há uma foto aceitável. Antes
  disso as amostras são juntadas em silêncio e o cômodo mostra "Desconhecido".
- A oferta é cancelada quando alguém já cadastrado aparece no mesmo cômodo e a "pessoa
  nova" se parece com ele (por exemplo, a mesma pessoa vista no escuro).

## 0.8.1

- A galeria antiga convertida (`galeria.json.migrada`) é apagada sozinha quando a galeria
  nova já está em uso.

## 0.8.0

- Várias câmeras: a opção **Câmeras** recebe um cômodo por linha (`room`, `source` e, opcional,
  `article`). A câmera única das versões anteriores é convertida sozinha.
- Cada cômodo vira um dispositivo no HA, para pôr na área dele. Cadastro, galeria e troca de
  nomes ficam no dispositivo comum e valem para todas as câmeras.
- As entidades da Sala mantêm os mesmos IDs.

## 0.7.0

- Código reorganizado em módulos; o mesmo motor roda no App e no programa do computador.
- Galeria gravada de forma segura, com cópia da versão anterior; arquivo ilegível nunca é apagado.
- Aprendizado só com rosto bom: grande, de frente, nítido, descoberto e sem óculos escuros.
- Duas pessoas se cruzando: um rosto bom no lugar de outro não herda o nome de quem estava ali.
- Câmera com limite de tempo para abrir e ler, e reconexão quando o vídeo trava.
- Opções com nomes em inglês, convertidas sozinhas com os valores configurados.

## 0.6.7

- Renomear IDs pelo HA (lista "ID para editar", "Novo nome do ID" e botão "Renomear ID").

## 0.6.6

- Opção **Apagar IDs**.

## 0.6.5

- Só cadastra ID com foto aceitável ou boa.

## 0.6.4

- Corrige a imagem da galeria que não aparecia no HA.

## 0.6.3

- Mostra no HA todos os cadastrados, com foto e ID.

## 0.6.2

- Instalação pelo repositório do GitHub e migração da galeria pelo `/share`.

## 0.6.1

- Avisa quando o cadastro fica sem foto.

## 0.6.0

- Escolha da melhor foto usa qualidade do rosto (eDifFIQA) e olhos abertos.

## 0.5.5

- Corrige travamento ao salvar a foto e melhora a escolha da foto.

## 0.5.3

- Primeira versão.
