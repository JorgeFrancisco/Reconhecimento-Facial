# Reconhecimento Facial

[English](DOCS.md)

Lê uma ou mais câmeras RTSP (direto da câmera ou via go2rtc), reconhece rostos com o uniface e
cria no Home Assistant, para cada ambiente, o sensor **Quem está no ambiente Sala**
(`sensor.quem_esta_no_ambiente_sala`), com o estado "Ana", "Ana e Desconhecido",
"Desconhecido", "Alguém não identificado" (viu um rosto, mas não foi possível saber de quem) ou
"Ninguém". A galeria de pessoas e o cadastro são comuns a todas as câmeras.

Cada ambiente tem os próprios sensores, com o nome dele: uma câmera no ambiente Escritório cria **Quem está no ambiente Escritório**
(`sensor.quem_esta_no_ambiente_escritorio`). Neste texto, a Sala é só o exemplo.

## O que vai para o Home Assistant

O HA recebe só o que serve às automações. Vídeo, cadastro, galeria, histórico, câmeras e ajustes ficam na **Página do App**.

- Em cada ambiente: **Quem está**, **Pessoa confirmada**, **Região de exclusão inválida** e os interruptores **Reconhecimento** e
  **Confirmar pessoas**.
- Em comum: o interruptor **Reconhecimento facial (todas as câmeras)** e o aviso **Pessoa nova para cadastrar**.

**Idioma das entidades.** É definido uma vez, quando o aviso inicial é aceito: português, se o Home Assistant estiver em português, ou inglês. Não
muda depois, nem com **Ajustes > Idioma**, que vale só para a página: as automações dependem dos nomes, dos estados e dos atributos. Instalações
de antes da versão 1.14.0 ficam em português.

| Em português | Em inglês |
|---|---|
| `sensor.quem_esta_no_ambiente_sala` | `sensor.who_is_in_sala` |
| `sensor.pessoa_confirmada_no_ambiente_sala` | `sensor.confirmed_person_in_sala` |
| `binary_sensor.regiao_de_exclusao_invalida_sala` | `binary_sensor.invalid_exclusion_zone_sala` |
| `switch.reconhecimento_sala` | `switch.face_recognition_sala` |
| `switch.confirmar_pessoas_sala` | `switch.confirm_people_sala` |
| `switch.reconhecimento_facial_geral` | `switch.face_recognition_all_cameras` |
| "Ninguém", "Desconhecido", "Alguém não identificado" | "Nobody", "Unknown", "Someone not identified" |
| "Sem câmera", "Desligado", "Erro na análise" | "No camera", "Off", "Analysis error" |
| `pessoas`, `nao_identificado`, `erro` | `people`, `unidentified`, `error` |
| `confianca`, `ultima`, `nome`, `rosto_de_verdade`, `quando` | `confidence`, `last`, `name`, `liveness`, `when` |

**Nenhum vídeo nem captura é gravado**, a não ser que você marque **Gravar vídeo** no Juntar amostras (vem desmarcado; veja
**Vídeo do Juntar amostras**). Ficam salvos, dentro do App, só a galeria de
embeddings (vetores numéricos dos rostos) e **uma foto por pessoa** (a melhor até agora). Cada pessoa tem uma pasta com o ID dela,
`/data/people/<ID>`, com a foto em `photo.jpg`. Nomes, amostras suspensas, câmeras e ajustes ficam no banco `/data/app.db`; os números das
amostras, e de onde cada uma veio, no `/data/samples.db`; o histórico, no `/data/history.db`.

Cada amostra é gravada uma vez e não muda mais. Os bancos são gravados de forma segura: ou a mudança entra inteira, ou nada muda. Cada um
tem uma cópia ao lado (`app.db.bak` e `samples.db.bak`), usada se o principal estiver estragado. O estragado é renomeado e guardado; o das
amostras sai depois de 30 dias, ou quando alguém é apagado. O `suspects.db` guarda o resultado da
conferência das suspeitas: pode ser apagado, é refeito. Se o `app.db` e a cópia dele se perderem, as pessoas voltam pelas amostras, e só
os nomes e as configurações precisam ser informados de novo. Se uma amostra estiver estragada, ela volta da cópia; sem cópia, só ela sai do
reconhecimento. Com o disco cheio, o App continua funcionando e tenta gravar de
novo a cada minuto. O histórico não tem cópia: se for estragado, recomeça com o que ainda puder ser lido.

O banco das amostras guarda também qual modelo de reconhecimento as gerou. Se for outro modelo, o App
para e explica no log, sem alterar nada: as amostras de um modelo não servem para outro.

## Limite de segurança

**O sensor de presença não detecta rosto falso.** Uma foto impressa ou uma tela (celular, tablet) diante da câmera pode
ser reconhecida como a pessoa, e o sensor **Quem está** mostra o nome dela normalmente.

O sensor **Pessoa confirmada no ambiente Sala** é mais rigoroso: exige rosto de frente em vários quadros seguidos,
semelhança de 0,60 ou mais e prova de vida, que recusou fotos e um vídeo no celular nos testes. Papel, tela
maior e luminosidade baixa não foram testados. Em um teste com 513 vídeos públicos, no entanto, ela deixou passar 83% das
tentativas. O atributo `confianca` traz a menor
semelhança desses quadros, de 0 a 100. Não é porcentagem de certeza. No infravermelho ninguém é confirmado.
A confirmação termina 5 s depois de a pessoa ser reconhecida pela última vez, logo depois de uma foto ou tela tomar o lugar dela
(três provas de vida ruins; uma só faz o App conferir todas as imagens seguintes) ou após 10 s sem outro quadro que serviria para confirmar (rosto virado ou abaixado, longe da câmera ou no infravermelho). Ela volta
quando a pessoa fica de frente para a câmera. Na aba Agora, o cartão da pessoa mostra "Identidade confirmada". Quando a confirmação não está sendo
renovada, mostra quanto falta e por quê, como "Identidade confirmada, termina em 00:04: fora de vista" ou "rosto virado ou abaixado". Quem não está confirmado
aparece com o motivo, como "Identidade não confirmada: longe da câmera".
O interruptor **Confirmar pessoas no ambiente Sala** desliga isso só naquele ambiente, na hora.

**Não use o reconhecimento sozinho para abrir fechadura ou portão, nem para desarmar alarme.** Se ele
fizer parte de uma automação dessas, exija também algo que uma foto não tenha, como senha, chave ou
confirmação no celular. Use à vontade para presença e conforto: luz, avisos, música.

## Consentimento e acesso

- O rosto usado para identificar alguém é dado pessoal sensível (LGPD). Avise e peça o consentimento das pessoas do local.
- Só administradores do HA abrem a página do App. É preciso ter o Supervisor 2026.10.4 ou mais novo, que informa ao App quem a abriu.
- Os modelos de rosto são de terceiros, e os principais são liberados só para pesquisa não comercial: veja
  [TERCEIROS.md](https://github.com/JorgeFrancisco/Reconhecimento-Facial/blob/main/TERCEIROS.md).

## Várias câmeras

Acrescente as câmeras na aba **Câmeras** da página do App. Vale o que estiver nas abas **Câmeras** e **Ajustes** dela.

Quem preferir pode preencher as opções do App no HA antes de iniciá-lo pela primeira vez. Depois disso, mudar essas opções não tem mais
efeito. Na opção **Câmeras**, coloque uma linha por ambiente:

```yaml
- room: Sala
  source: rtsp://172.30.32.1:8554/sala
- room: Escritório
  source: rtsp://172.30.32.1:8554/escritorio
```

- `room`: nome do ambiente; `source`: endereço RTSP, da própria câmera
  (`rtsp://usuario:senha@IP:554/...`; caracteres especiais da senha com `%`, ex.: `@` = `%40`,
  `#` = `%23`) ou de um stream do go2rtc (para câmera sem RTSP, como as Xiaomi).
- `detect_source` (opcional): o **stream secundário** da mesma câmera (em muitas câmeras, o mesmo endereço
  com `subtype=1`; de preferência 640x360, na proporção do principal: um secundário achatado em
  640x480 é esticado de volta). Para a câmera mandar o secundário uma vez só, ao App e ao vídeo da
  página, use um stream do go2rtc que só o repassa (`rtsp://172.30.32.1:8554/<nome>`). Com ele, o App acha e acompanha os rostos no secundário, que é leve e
  chega sem atraso, e usa o `source` (principal) só para reconhecer: leva a caixa do rosto para o
  principal, acha o rosto de novo só num recorte em volta dela e reconhece com o detalhe dos 3 MP.
  O quadrado da página sai do secundário e anda junto com o vídeo. Se o principal ficar para trás
  (rede da câmera), o rosto espera a próxima imagem em sincronia para ser reconhecido; o log de
  minuto mostra `sem_sincronia=` e `recorte_sem_rosto=`. Se o recorte do principal
  passa 30 s sem achar o rosto que o secundário vê com folga, o App reabre o principal (fica no log).

  O principal **só fica aberto quando precisa**: abre com movimento (sensor da câmera ou o
  detector do App), com um rosto visto, com alguém no ambiente ou durante cadastro e Juntar
  amostras, e fecha depois de 2 min sem nada disso. O secundário fica sempre aberto.

  ```yaml
  - room: Escritório
    source: rtsp://usuario:senha@IP:554/cam/realmonitor?channel=1&subtype=0
    detect_source: rtsp://usuario:senha@IP:554/cam/realmonitor?channel=1&subtype=1
  ```
- O App lê o RTSP com o ffmpeg, decodificando na **placa de vídeo** do servidor (Intel, VAAPI):
  reduz a imagem para no máximo 1920 de largura e fica só com os quadros que analisa (um a mais
  por segundo que a opção `fps`), descartando os outros sem segurar nenhum. Assim o stream principal da câmera, mesmo HEVC de 3 MP a 30
  quadros, pesa pouco no processador e chega sem atraso. Se a placa de vídeo falhar, o ffmpeg
  usa o processador (aviso no log). A senha nunca aparece no log.
- O nome do ambiente vira o identificador das entidades no HA: sem acentos, em minúsculas e com
  `_` no lugar de espaço e pontuação ("Sala 1" e "Sala-1" viram os dois `sala_1`). Um ambiente
  cujo identificador coincidiria com o de outro (o mesmo nome escrito de outro jeito, ou
  "Sala Confirmada" junto com "Sala", que já tem a entidade "Pessoa confirmada no ambiente Sala") ou que não tem letras ou
  números latinos é **ignorado**, com o motivo no log do App; os demais funcionam normalmente.
- Cada ambiente vira um **dispositivo** no HA ("Reconhecimento Facial - Escritório"). Em Configurações > Dispositivos, ponha cada
  um na área do ambiente.
- Na página do App, dois botões por câmera mudam a lista de quem está no ambiente: **Malha facial na lista** (rosto ao vivo e malha
  de quem está na imagem) e **Foto do cadastro na lista**. Um não muda o outro, e a escolha da foto fica salva entre reinícios.
- **Marcar rostos no vídeo** (desligado ao iniciar o App) desenha na página um quadrado sobre cada rosto que o detector acha.
  Na aba **Agora** e na ficha da pessoa, o ícone de rosto acima da imagem faz o mesmo.
- **Zoom na tela cheia:** na aba **Agora**, abra a **Tela cheia** e aproxime com dois dedos. Um dedo arrasta a imagem, e dois toques ampliam
  ou voltam ao normal.
- A **galeria e o cadastro são comuns**: quem é cadastrado numa câmera é reconhecido em todas,
  e a pessoa nova pode ser cadastrada de qualquer ambiente, na aba **Pessoas**.
- Cada câmera a mais pesa na CPU: com alguém em dois ambientes ao mesmo tempo, cada um é
  analisado menos vezes por segundo.

## Quando a análise falha

O sensor **Quem está no ambiente Sala** também avisa quando o App não consegue ver o ambiente, para uma
automação não confundir isso com ambiente vazio:

- **Sem câmera**: o vídeo caiu. Com dois streams, também
  quando o principal ainda não mandou nenhuma imagem ou está aberto há 15 s sem mandar.
  O tempo sem imagem não conta como ausência: quando ela volta, quem estava no ambiente reaparece e só
  sai depois do tempo de presença que faltava, se não for visto.
- **Erro na análise**: o vídeo chega, mas a análise falha há 3 s ou mais. O atributo `erro` diz o
  motivo, e a página do App mostra o mesmo aviso. Os
  outros ambientes seguem normais, e o log do App tem o erro completo.

Uma falha isolada não muda nada. Quando a análise volta, o estado normal volta automaticamente: o tempo
sem ver o ambiente não conta como ausência, então quem estava lá continua até o **Tempo de presença**
acabar. Numa automação que apaga a luz, espere o estado "Ninguém" em vez de "qualquer estado que não
seja um nome".

## Passagens (histórico detalhado)

O sensor **Quem está no ambiente Sala** só mostra o nome de quem foi reconhecido e a pessoa nova do cadastro.
Quem passa sem ser reconhecido (rosto de lado, longe, parecido com alguém mas sem certeza)
aparece como "Alguém não identificado", se não houver ninguém com nome no ambiente. Para contar a história toda, toda vez que um rosto sai de vista, a aba
**Histórico** da página do App recebe uma linha como

- `13:00:50 Ana (semelhança: Ana 0.71, Fulana 0.03)`
- `13:38:31 Desconhecido: parecido com Fulana, sem semelhança suficiente para dar o nome (semelhança: Fulana 0.44, Ana 0.02)`
- `09:54:56 Desconhecido: rosto pequeno, borrado ou de lado em 12 de 14 quadros (...)`
- `13:00:50 Pessoa nova: oferta de cadastro aberta (24 amostras, 11 com qualidade) ...`
- `18:02:20 [Sala] Rosto ignorado (foto ou tela, sem sair do lugar, ...)`: uma foto num porta-retratos ou numa tela, que
  não conta como pessoa. Leva alguns segundos; um rosto já reconhecido pelo nome não entra nesta regra

Cada passagem traz também o motivo, a duração, o maior tamanho do rosto em px, o ângulo e a luz. Só texto e números: nenhuma imagem.

## Página do App

Abra em **Configurações > Apps > Face Recognition > Abrir interface web**. O login é o do Home Assistant.

- **Agora:** a pessoa nova ou o visitante que espera um nome, com um botão para informar quem é, e quem está em cada ambiente, com o ID, a cor de cada pessoa (a mesma da galeria) e se ela está na imagem agora ou em quanto tempo sai do ambiente, a luz e a situação da câmera, atualizados a cada 3 segundos. Mostra também a
  imagem ao vivo e, se a câmera girar (ONVIF, com usuário e senha no `source`), os botões de direção e o passo do movimento.
- **Pessoas:** a galeria (com mais de 60 pessoas, em partes e com busca por nome ou ID), a pessoa nova para cadastrar, as amostras suspeitas e suspensas e os pares parecidos. Toque em uma pessoa para abrir a
  ficha: renomear, apagar, Juntar amostras, Trocar foto e a origem de cada amostra.
- **Histórico:** quem esteve em cada ambiente, as passagens e as mudanças de luz dos últimos 30 dias, só com texto e números.
- **Estatísticas:** os números de hoje, de 7 ou de 30 dias, de todos os ambientes ou de um só. **Resumo** traz as passagens, os rostos detectados e quem
  foi visto por último; **Ambientes** compara o tempo com alguém, o horário mais ocupado e a luminosidade; **Reconhecimento** mostra quanto cada
  pessoa é reconhecida e por que um rosto ficou sem nome; **Consumo** mostra o processador, a memória, a placa de vídeo e cada modelo. O App guarda um total por
  hora, só com números, pelo mesmo prazo do histórico. O percentual de cada pessoa é uma estimativa: a passagem sem nome conta para a pessoa mais parecida.
- **Ajustes:** os limites do reconhecimento, do aprendizado, do ritmo e do processamento, com o valor padrão de cada um.
- **Idioma:** português ou inglês, em **Ajustes > Idioma**. No **Automático**, a página segue o idioma do Home Assistant ou, fora dele, o do
  navegador. A escolha não muda as entidades do Home Assistant nem o log.
- **Câmeras:** acrescentar, testar, editar e remover câmeras, o interruptor geral, os botões de cada câmera e a região de exclusão. **Reconhecer rostos**, **Confirmar pessoas** e o geral
  também são interruptores do Home Assistant: mudar em um lugar muda no outro. O botão **Usar o sensor de movimento da câmera** só aparece nas câmeras com a opção `motion_entity`.

## Região de exclusão

Uma tela que passa fotos, ou um quadro com o rosto de alguém, pode aparecer como "Desconhecido". Para o App ignorar esse
lugar, abra a página dele, vá em **Câmeras** e aperte **Abrir** em Região de exclusão,
marque os quadradinhos sobre a tela e aperte **Salvar região**. No celular, use dois dedos ou **+** para ampliar e **Mover imagem**
para chegar ao lugar certo. **Desfazer** volta uma marcação de cada vez, inclusive o **Desmarcar tudo**, e **Voltar à região salva** descarta
o que ainda não foi salvo.

- Só é ignorado o rosto **pequeno** (até 4% da largura da imagem, 77 px em 1920) e que está quase todo dentro da região.
  Quem passa na frente tem o rosto maior e continua sendo reconhecido. Alguém longe, bem atrás da região, pode ser
  ignorado: marque só a tela, sem muita folga.
- O rosto ignorado não conta como pessoa, não aparece nas Passagens, não acelera a busca e não abre oferta de cadastro.
- **Se a câmera girar**, a região deixa de ser válida em alguns segundos, para não esconder outro lugar, e volta a ser válida quando a
  câmera voltar ao mesmo enquadramento. Mudar a luz, abrir uma porta ou mover uma cadeira não conta como giro.
  Com a imagem muito escura ou quase toda tapada por mais de 30 s, o App não consegue
  conferir, e ela também deixa de ser válida até conseguir.
- **Revalidar região:** com a região inválida, a página mostra os quadradinhos salvos em âmbar (em vermelho, ela é válida) e um aviso. Se eles estiverem sobre o
  lugar certo, aperte **Revalidar região**: o App passa a usar a imagem atual como referência. Se não estiverem, marque uma nova região.
- **Ver a região no vídeo:** na aba **Agora** e na ficha da pessoa, o ícone de quadro listrado mostra ou oculta a região sobre a imagem. Ele só
  aparece se houver uma região marcada, e a escolha vale para aquele navegador. A região funciona do mesmo jeito, à mostra ou não.
- O sensor **Região de exclusão inválida** de cada ambiente (`binary_sensor.regiao_de_exclusao_invalida_...`) liga depois de 2 minutos
  seguidos nessa situação e serve para uma automação avisar no celular, por exemplo.
- A imagem vai da memória para a página e não é gravada. Ficam guardados os quadradinhos e pontos numéricos de até 6 vistas do
  lugar, com luzes diferentes, que servem para perceber o giro. Eles continuam guardados se o App reiniciar.
- O banco guarda quando a região passa a ser válida e quando deixa de ser (`messages`) e quantos rostos ela ignorou em cada minuto
  (`minutes`, coluna `excluded`). Cada rosto ignorado é uma linha de `ignored`, com o tamanho e a posição. Com `moved` perto de 0, é a foto da tela; se ele
  andou, pode ser uma pessoa: refaça a região com menos folga.

## Cadastrar uma pessoa nova

Quando entra alguém que o App não conhece, ele começa a juntar amostras do rosto
(só em memória) e o ambiente mostra "Desconhecido". Com 8 amostras do mesmo rosto
acompanhado (não precisam ser seguidas: quadro ruim não conta, mas também não zera), ele liga
o sensor **Pessoa nova para cadastrar**, e na aba **Pessoas** da página do App aparecem o rosto dela, o campo do nome e o
botão de cadastrar.

Quem passa sem parar também conta: imagens boas de passagens diferentes da mesma pessoa, no mesmo ambiente e em até
5 minutos, são somadas. Só somam rostos bem parecidos entre si e que não lembrem ninguém já cadastrado.

- **Foto ruim** (pessoa vista sempre de longe ou no escuro): a oferta aparece mesmo assim,
  com a melhor foto que houver e o aviso `foto ruim: confira quem é antes de cadastrar`. Se
  ela se parecer com alguém cadastrado, o status começa com `ATENÇÃO, parece Fulana`. A foto
  é substituída automaticamente quando aparecer uma aceitável.
- **Nome sugerido**: se a pessoa nova se parece com alguém cadastrado, o campo do nome
  já vem com o nome dele (só com o campo vazio); se não for, troque antes de
  cadastrar. Quando a oferta encerra, a sugestão sai do campo.
- **Cadastro recusado**: o motivo fica 1 minuto na aba **Pessoas** e vai para o
  log (`Cadastro de Fulana recusado: ...`); a oferta continua aberta.
- **Só amostras com qualidade entram no cadastro**: a mesma qualidade mínima do aprendizado
  (opção **Qualidade mínima para aprender**, 0,35). Rosto pequeno ou escuro gera amostra com
  ruído, e um cadastro feito só com elas atrairia quadros ruins de outras pessoas. O status
  mostra quantas têm qualidade (`24 amostras, 11 com qualidade`); com menos de 8, o cadastro
  é recusado e diz por quê.

### Completar um cadastro fraco

Um cadastro com poucas amostras (menos de 3, por exemplo feito por outra câmera) pode não
reconhecer a pessoa nesta câmera: ela aparece como "parecido com Fulana" ou "pessoa nova".
Nesse caso o App junta amostras dela como pessoa nova, a oferta aparece e o status diz com
quem ela se parece:
`Parece Fulana (0.45): se for, digite "Fulana" para completar o cadastro`. Digitando o nome
e cadastrando, as amostras vão para o ID que já existe. Um cadastro que
já é completo só recebe amostras da pessoa nova com foto aceitável, para dar para conferir
que é a mesma pessoa.

### Cadastro guiado (juntar amostras de um ID)

Quando a pessoa só passa de lado e a oferta não chega a aparecer, dá para juntar amostras
dela a pedido: na aba **Pessoas**, abra a ficha dela, escolha a câmera, acima do vídeo, e o tempo e aperte **Juntar amostras**. Durante
esse tempo (padrão de 30 segundos), o App guarda nesse ID os rostos bons (nítidos, de frente ou virados até uns 60 graus) que
aparecerem; peça para a pessoa ficar **sozinha** na frente da câmera, começar olhando para ela e depois
virar o rosto devagar para os dois lados. O andamento e o resultado
aparecem na própria ficha.

Para não guardar o rosto de outra pessoa: só valem quadros com um rosto na imagem (um objeto parado
confundido com rosto deixa de contar depois de uns 4 segundos), o
primeiro rosto bom define a pessoa (outros rostos e outras câmeras são ignorados), rosto
reconhecido como outra pessoa cadastrada é ignorado e, no fim, amostras que destoam da média
são descartadas. Com menos de 4 rostos bons nada é guardado.

Quem já tem 15 amostras ou mais naquela luz não recebe rosto com nota de qualidade abaixo de 0,10. Quem tem menos aceita
qualquer nota: uma amostra fraca é melhor que nenhuma.

O resultado mostra, para cada luz, quantas amostras foram aceitas, quantas entraram no lugar de piores ou repetidas e
quantas foram recusadas, com o motivo. A média dos rostos também é candidata, por isso a soma dá um a mais que os rostos
bons. No fim aparecem os rostos descartados antes disso: ruins, com mais de uma pessoa na imagem ou de outra pessoa.

#### Vídeo do Juntar amostras

Com **Gravar vídeo** marcado na ficha da pessoa (vem desmarcado), o botão **Juntar amostras** também grava o
stream principal da câmera escolhida, na qualidade original e sem áudio, enquanto o Juntar amostras estiver ativo: se ele
terminar antes do tempo, o vídeo termina junto. Serve para
conferir o que a câmera viu quando as amostras saem ruins.

- **Ver vídeo**, na ficha da pessoa, abre o vídeo no player do navegador. Se ele não aceitar o formato da câmera, a página oferece baixar o arquivo.
- O vídeo fica **só no App**, com o ID no nome (`FACE-XXXXXXXX.mp4`): só o último de cada pessoa. Em **Ajustes > Pasta do vídeo**, dá para escolher
  **Mídia** (`Mídia > reconhecimento_facial`) ou **Pasta share** (`/share/reconhecimento_facial/videos`). A mudança vale para os próximos vídeos.
- É apagado 1 hora depois de terminar. Com o App parado ninguém apaga: o vencido sai quando ele abrir de novo.
- **Apagar vídeo** apaga na hora o vídeo da pessoa. As amostras ficam.
- **Parar e guardar** encerra o vídeo ali; **Cancelar e descartar** e apagar a pessoa o apagam na hora.
- Só no App, ele é visto apenas pela página, por administradores, e fica fora do backup. Em Mídia ou em share, quem tem acesso a essas pastas do HA
  também o vê, e um backup do HA com elas, feito nessa hora, leva o vídeo junto.

Se alguém já cadastrado aparece no mesmo ambiente e a "pessoa nova" se parece com ele, era
essa pessoa num quadro ruim (por exemplo, no escuro): a oferta é cancelada.

- A oferta **não tem prazo**: fica até aparecer **outra pessoa** (conhecida ou não)
  depois que a pessoa nova saiu de vista. Assim dá para cadastrar quem passou sem ninguém
  ver na hora; o status mostra o horário em que ela foi vista.
- Quem já estava no ambiente junto com a pessoa nova não encerra a oferta. Alguém conhecido em **outro ambiente** também não.
- Se entrar **outra** pessoa desconhecida, o cadastro passa para ela (a mais recente
  tem prioridade).
- Se o nome digitado já existir, as amostras são somadas a essa pessoa.
- Foto **aceitável** é nota 120 ou mais, **boa** 400 ou mais; abaixo disso é ruim. A foto é
  substituída automaticamente quando aparece uma melhor (nota pelo menos 15% maior). A nota conta nitidez, luz,
  cabeça de frente, olhos abertos e o olhar: quem olha para baixo, como para um monitor, fica com nota
  ruim. Ela só serve para mostrar quem é; o reconhecimento usa as amostras, não a foto.
- Se ninguém der nome até o fim da oferta, a pessoa fica guardada como **Visitante**
  (amostras com qualidade, pelo menos 16, e a melhor foto, mesmo ruim). Quando ela voltar, a
  oferta reaparece para dar o nome; dá também para dar o nome depois, **sem ela presente**,
  na ficha do visitante, aba **Quem é?**.

### Amostras suspeitas e suspensas

O App confere se alguma amostra de um cadastro é de outra pessoa (por exemplo, por um nome digitado errado). Conforme
as evidências, ele avisa ou suspende. **Nada é apagado.**

**Amostras suspeitas** permanecem em uso. Nos atributos, cada alerta traz a pessoa e o ID, o tipo, com quem parece, as
evidências com os números, por que não foi suspensa, desde quando, e as amostras (código, gaveta de luz e posição).

- **parece outra pessoa**: está mais perto do conjunto de outra pessoa cadastrada, com pelo menos três evidências.
- **não combina com o cadastro**: quase não se parece com as outras. É um sinal fraco: rosto de lado, borrado ou com
  luz muito diferente também pode causar isso. Nunca é suspensa.
- **entrou sem combinar com o cadastro**: um cadastro com nome que já existe, um visitante juntado a alguém ou um
  Juntar amostras trouxe amostras diferentes das que havia. O aviso aparece também no resultado.

**Amostras suspensas** saem do reconhecimento e do aprendizado. Só acontece no tipo "parece outra pessoa", com todas as
evidências fortes ao mesmo tempo. O App não suspende, só avisa, quando:

- um dos dois cadastros tem menos de 5 amostras sem suspeita, ou a outra pessoa é um visitante sem nome;
- seria mais de um terço do cadastro (o lado errado pode ser o outro);
- os dois cadastros se parecem demais: pode ser a mesma pessoa com dois nomes. **Isso inclui parentes muito
  parecidos**, como irmãos, até você confirmar que são pessoas diferentes (veja abaixo).

Na entrada, as amostras são comparadas com as que o cadastro já tinha. Se a maioria é de outra pessoa, todas as que
chegaram ficam suspensas e o resultado diz isso.

Para devolver, abra a aba **Pessoas** e restaure uma, ou todas de uma pessoa, na lista de amostras suspensas. Ela volta ao lugar que tinha e não é mais suspensa. No computador: `--suspects` lista e
`--restore CÓDIGO` devolve. A opção **Suspender amostras de outra pessoa** desliga a suspensão e mantém os avisos.

**Parentes parecidos.** A aba **Pessoas** mostra os pares de cadastros em que essa última trava vale. Se os dois
são pessoas diferentes, aperte **São pessoas diferentes** no par. Só a trava desse par sai:
as outras exigências continuam. Não confirme se for a mesma pessoa com dois nomes, porque amostras certas poderiam ser
suspensas. **Desfazer confirmação** volta atrás, mas não restaura o que já foi suspenso. A confirmação vale para os
IDs, então continua se você trocar o nome. Sem nenhum par parecido, a lista fica vazia e não há nada a confirmar. No
computador: `--different ID ID` e `--undo-different ID ID`.

Limites: se as amostras erradas forem a maioria de um cadastro pequeno, o App pode achar que elas são as certas. Quem
não está cadastrado não é reconhecido como "outra pessoa": gera só o aviso fraco. Não há imagem de cada amostra,
porque o App não guarda uma.

A conferência roda quando alguma amostra muda, no máximo uma vez por minuto e uma pessoa por vez. Os alertas e o
histórico ficam no banco do App. As suspensas continuam inteiras na pasta da pessoa, marcadas no banco com o motivo e a data, e também
entram na exportação da galeria. Os dados de um ID apagado saem junto com ele.

### De onde veio cada amostra

Desde a 1.3.33, cada amostra nova guarda, dentro da galeria, a câmera, a data, como entrou (cadastro, visitante, Juntar
amostras ou aprendizado), o tamanho do rosto, o ângulo, o brilho e a qualidade. Nenhuma imagem é guardada. A ficha
de cada pessoa, na aba **Pessoas**, mostra quantas vieram de cada ambiente, quantas há em cada ângulo e em cada luz, e os dados de
cada amostra; as mais antigas aparecem sem origem registrada. O ângulo e a qualidade decidem que amostra
sai quando um conjunto enche.

Na primeira abertura, a galeria é convertida para o formato novo, com as mesmas amostras. As versões até a 1.3.32 não abrem o formato novo: para
voltar, restaure um backup do App feito antes da atualização. O que foi aprendido depois dele se perde.

Desde a 1.9.0, os dados da pessoa ficam no banco do App (`app.db`) e, desde a 1.12.0, as amostras ficam no `samples.db`; em arquivo, fica só a
foto (`people/<ID>/photo.jpg`). Na primeira partida, o que está no formato de uma versão anterior é passado para os bancos, lido de volta, conferido
e só então apagado. Um arquivo estragado não é apagado na hora: fica 30 dias em `/data`, com `.broken-` e a data no nome, ou até alguém ser apagado do
cadastro. A cópia exportada e a cópia diária continuam com todas as pessoas num
`gallery.json` só. As versões anteriores não abrem o formato novo: para voltar, restaure um backup do App feito antes da atualização.

## Gerenciar os cadastrados

Tudo é feito na aba **Pessoas** da página do App. Toque em uma pessoa para abrir a ficha. Ela tem as abas
**Juntar amostras**, **Trocar foto**, **Renomear**, **Amostras** e **Apagar**; os dados da pessoa e a câmera ficam sempre à vista:

- **Renomear:** não dá para usar o nome de outra pessoa.
- **Trocar foto** (ex.: mão na frente do rosto): escolha a câmera acima do vídeo (só ela troca a foto) e o tempo (padrão de 120 s, de 10 a 600).
  Nesse tempo, a primeira foto aceitável da pessoa (de frente, nítida e com luz) troca a atual, e uma melhor ainda a troca até o
  fim. Sem nenhuma aceitável, fica a foto anterior. **Parar** encerra antes do tempo. **Cancelar e voltar foto** volta a foto de
  antes, mesmo se veio uma nova. A foto com o rosto coberto (mão, máscara) já vale um décimo da nota, mas o App nem sempre percebe
  a mão.
- **Apagar:** quem tem nome só é apagado com esse nome digitado. Saem as amostras, a foto e a cópia de segurança; esta ação não
  pode ser desfeita.
- **Quem é?** (só na ficha de um visitante, no lugar de Renomear): escolha a pessoa da galeria ou **Outra pessoa, ainda sem cadastro**.
  A lista traz as 60 mais parecidas; com mais gente no cadastro, procure as outras por nome ou ID. O botão
  **Informar quem é**, dos cartões das abas Agora e Pessoas, abre essa parte; se a pessoa nova ainda não estava guardada, ela passa a ser um visitante.
  - Para alguém da galeria, o App mostra antes o que mudaria: amostras que entram, que saem (as muito parecidas com outras melhores ou mais
    recentes) e que ficariam suspensas por parecerem de outra pessoa, o cadastro hoje e depois, e se a foto mudaria. Também diz se recomenda juntar.
    Os números são os do momento: se o visitante estiver diante da câmera, podem mudar um pouco até a confirmação.
  - **Juntar ao cadastro** passa as amostras, e a foto, se for melhor que a atual. Ajuda quando o App ainda não conhece a pessoa naquele ambiente.
  - **Não juntar e apagar o visitante** não muda o cadastro. Quem era fica anotado no banco.
- Também dá para apagar pela opção **Apagar IDs** (um por linha), reiniciando o App.

## Aprendizado

Quando reconhece alguém com segurança, o App guarda de tempos em tempos (no máximo a cada
15 s) uma amostra nova da pessoa, para melhorar com o ângulo e a luz da câmera. Só aprende
com rosto **bom**: grande, de frente, nítido (qualidade eDifFIQA de 0,35 ou mais, opção
**Qualidade mínima para aprender**), sem
máscara ou mão cobrindo e sem óculos escuros. Foto ou tela diante da câmera também não é aprendida
(prova de vida; não vale no infravermelho), nem abre oferta de cadastro, e o rosto não pode
encher a imagem. Também precisa estar parecido o bastante com o
cadastro (opção **Limiar para aprender**, 0,6) e não ser quase igual a uma amostra que já
existe (0,85 ou mais), a não ser que possa tomar o lugar dela (veja **Amostras de luminosidade normal e de luminosidade baixa**). O banco guarda a cada minuto quantas vezes aprendeu e quantas recusou,
com o motivo (`rosto_ruim`, `poucos_quadros_bons`, `filtro`, `semelhança_baixa`,
`quase_igual`, `foto_ou_tela`, `perto_demais`), e cada passagem diz o que houve em cada tentativa.

## Segundo modelo na dúvida

Com a opção **Segundo modelo na dúvida** (vem desligada), o App usa também um modelo de reconhecimento maior, que acerta
mais com rosto escuro, borrado ou pequeno, mas é bem mais lento. Por isso ele não olha todos os rostos:

- O modelo de sempre continua em todas as leituras. Se ele tem certeza, nada muda.
- Se ele acha alguém parecido, mas até 0,10 abaixo do **Limiar de reconhecimento**, o maior confere os melhores rostos
  daquela passagem, no máximo dois, e pode **confirmar** o nome, cerca de 1 segundo depois. Ele nunca dá o nome de outra pessoa.
- As câmeras não esperam por ele. Com a câmera no infravermelho ou diante de foto ou tela, ele não é usado.
- O nome dado por ele vale para a presença e as passagens, mas não ensina a galeria nem conta como pessoa confirmada.

O maior precisa das próprias amostras, feitas da imagem. O App não guarda imagens das amostras, então **as antigas não servem**:
depois de ligar a opção, use **Juntar amostras** com cada pessoa. O que o App aprende sozinho também conta. Ele só ajuda quem
tem 10 ou mais; o log mostra quantas cada um tem. Apagar uma pessoa ou uma amostra apaga também a do segundo modelo. Essas
amostras não entram na cópia do **Exportar galeria**, só no backup do HA.

Na primeira vez, ele baixa 174 MB. Enquanto a opção está ligada, o App usa mais memória e, por cerca de 1 segundo a cada
conferência ou amostra nova, mais processador.

## Placa de vídeo

Com a opção **Usar a placa de vídeo** (vem desligada), os modelos que procuram e reconhecem rostos, e o segundo modelo, rodam
na placa de vídeo Intel. O processador fica mais livre, e o segundo modelo responde bem mais rápido: num Celeron J4125, cerca de
0,15 s por rosto, no lugar de 1 s.

- Se a placa falhar, o modelo volta sozinho ao processador, com o motivo no log.
- **Conferir as respostas da placa** (vem desligado): na partida, e depois a cada 500 respostas de cada modelo, a resposta da placa
  é comparada com a do processador. Se diferir demais, o modelo também volta a ele. Desligado, o App confia na placa: uma
  resposta errada sem aviso de erro, como as de algumas placas Intel antigas com programas desatualizados, não seria percebida.
- **Manter modelos de reserva na memória** (vem desligado): os modelos do processador ficam prontos para assumir na hora. Com o
  segundo modelo ligado, usa cerca de 400 MB a mais. Desligado, eles só são carregados para conferir ou para assumir, em alguns segundos.
- Se o driver derrubar o App durante o teste da partida, ele inicia de novo sem a placa. Para testar outra vez, desligue e ligue a opção.
- A partida demora mais, porque os modelos são preparados para a placa.
- Qualidade do rosto, ângulo, prova de vida e malha facial continuam no processador.

## Duas pessoas se cruzando

Cada rosto é acompanhado entre quadros e mantém o nome por alguns segundos em quadros
ruins. Se um rosto **bom** aparecer no lugar de outro e não for parecido com ele, é tratado
como outra pessoa e não herda o nome de quem estava ali.

## Atualização de versões antigas

Ao atualizar, as opções e a galeria são convertidas automaticamente, mantendo os valores configurados:

- **Da 0.6 para 0.7 ou mais nova:** as opções passaram a ter nomes em inglês (`limiar` virou
  `threshold`, por exemplo) e a galeria e as fotos mudaram de formato.
- **Da 0.7 para 0.8 ou mais nova:** as opções `source` e `room` (uma câmera só) viraram a
  lista **Câmeras**.

As novidades de cada versão aparecem no aviso de atualização do HA (arquivo `CHANGELOG.md`).

## Amostras de luminosidade normal e de luminosidade baixa

Cada pessoa tem duas gavetas de amostras: **luminosidade normal** e **luminosidade baixa**
(imagem escura, ou câmera no infravermelho, quando a imagem fica sem cor). Para o
reconhecimento, a mesma pessoa no escuro é quase outra pessoa, então o App guarda cada amostra
na gaveta da luz em que ela foi vista e compara o rosto com as duas.

Cada gaveta tem três conjuntos, com até 45 amostras cada: **de frente** (até 20° para cada lado), **virado para a
esquerda** e **virado para a direita** (da imagem). Enquanto há espaço, todo rosto bom entra. Com o conjunto cheio, das
duas amostras mais parecidas sai a de pior qualidade, então uma ruim não tira o lugar de uma boa. A nota de qualidade já
cai com rosto pequeno, borrado, escuro ou virado. As amostras de antes da 1.3.33 não têm ângulo: ficam no espaço que
sobra e são as primeiras a sair. A do cadastro original nunca sai.

Uma amostra nova quase igual a uma guardada (0,85 ou mais) toma o lugar dela em dois casos: se a guardada é de formato
antigo (sem ângulo ou sem nota) e a nova tem nota de 0,10 ou mais, ou se as duas são do mesmo ângulo e a nova tem nota
melhor. Nos outros casos, a nova é recusada. Assim as antigas saem aos poucos, sem deixar de reconhecer a pessoa.

Quem não é reconhecido no escuro (ou só no escuro) melhora com o **cadastro guiado** feito com
luminosidade baixa: as amostras vão para a gaveta de luminosidade baixa e não apagam as de luminosidade normal.

A aba **Agora** mostra a luz que cada câmera vê: **Luminosidade normal**, **Luminosidade
baixa** (imagem colorida, mas escura) ou **Infravermelho ligado** (imagem sem cor). Ela só muda depois de
10 s com a mesma luz, então tentativas rápidas da câmera de sair do infravermelho não aparecem; o
aba **Histórico** guarda a hora de cada troca, e a tabela `lights`, a cor e o brilho.

### Recuperar amostras de um backup

O Home Assistant desliga o App durante o backup e o liga de novo em seguida: o reconhecimento para por alguns instantes, e os arquivos são copiados em acordo.

Para devolver amostras perdidas, tire o arquivo `samples.db` de um backup do App e copie para `/share/reconhecimento_facial` com o nome
`juntar_amostras.db`. De um backup da 1.8.0 à 1.11.0, copie a pasta das pessoas (`people`) com o nome `juntar_amostras`. De uma cópia com todas as pessoas, ou de um backup até a 1.7.1, copie o `gallery.json` com o nome
`juntar_amostras.json`. Na próxima vez que o App iniciar, as
amostras de cada ID que ainda existe voltam (a do cadastro original em primeiro) e o que foi copiado
ganha o final `.juntado`. Nada é criado: IDs que não existem mais são ignorados.

## Consumo de processamento

Com alguém no ambiente, o App procura rostos em todos os quadros (opção **Quadros por
segundo**, 4 por padrão). Com o ambiente vazio, procura uma vez por segundo (opção
**Intervalo com o ambiente vazio**, 1 s), ou na hora se houver uma mudança grande na imagem.

Com alguém já reconhecido com certeza, o App economiza de duas formas:

- O rosto dessa pessoa só é reconhecido de novo a cada 2 s; entre uma conferência e outra, o
  App só acompanha a posição dele. Um rosto novo, ou outro rosto passando na frente (mais
  perto ou mais longe da câmera), é reconhecido na hora.
- Se todos na imagem já foram reconhecidos e nada se mexe há 2 s (alguém parado na mesa, por
  exemplo), a detecção cai para 1 vez por segundo. Qualquer movimento volta ao ritmo normal
  na hora.

A aba **Estatísticas** mostra quantas vezes cada modelo rodou, quanto tempo levou e o uso do processador.

### Registros no banco

O log do App tem só a partida, os avisos e os erros. Os registros ficam em tabelas do banco (`history.db`), pelo prazo de **Dias guardados** e
só com texto e números. Cada linha tem a hora (`at`, em segundos desde 1970) e o ambiente (`room`).

| Tabela | O que guarda |
|---|---|
| `minutes` | O resumo de cada minuto de um ambiente: procuras, rostos, tempos, luz e aprendizado |
| `cpu` e `delays` | Uso do processador por parte do App e por vídeo, e o atraso de cada vídeo, a cada minuto |
| `people` | O ID e o nome de cada pessoa do cadastro. Não vence com os **Dias guardados** |
| `passages`, `passage_people` e `readings` | Cada passagem, a semelhança com cada pessoa e cada leitura do rosto, ligadas pelo número da passagem |
| `ignored` | Rostos ignorados, objetos confundidos com rosto e rostos na região de exclusão |
| `second_model`, `lights` e `refusals` | Nomes dados pelo segundo modelo, trocas de luminosidade e recusas da confirmação |
| `starts` e `saves` | Cada partida do App, com a versão e o tempo para abrir o cadastro, e o tempo de cada gravação dele. As partidas não vencem |
| `messages` | Os outros acontecimentos, por extenso |

Para consultar, a página responde em `api/records?table=passages&room=sala&limit=100`, com o mesmo acesso dela (`start` e `end` limitam o período).
Se o banco falhar, os registros voltam a sair no log.

Os registros são ligados à pessoa pelo ID: ao renomear alguém, as estatísticas continuam somando tudo na mesma pessoa. Ao apagar um ID, os
registros antigos ficam só com o nome da época. O total de reconhecimentos e o último visto também ficam
nessa tabela. O cadastro e as amostras ficam em outros dois bancos, e as fotos, em arquivos.

Quando uma versão nova muda as tabelas, o App converte o banco na partida, tudo ou nada: se não der certo, o de
antes continua como estava.

### Desligar o reconhecimento

- **Reconhecimento no ambiente Sala** (um interruptor por ambiente, no dispositivo do ambiente): desligado,
  o App fecha o vídeo daquela câmera (o go2rtc também para de converter o stream), quem
  estava lá sai na hora e o sensor **Quem está** fica em "Desligado".
- **Reconhecimento facial (todas as câmeras)** (no dispositivo "Cadastro e galeria"):
  desligado, nenhuma câmera é processada, seja qual for o interruptor de cada ambiente (eles
  guardam o estado). Ao religar, cada ambiente volta ao que o interruptor dele diz.
- Os interruptores ficam como foram deixados mesmo depois de reiniciar o App.
