# Reconhecimento Facial

[English](README.md)

App do Home Assistant que informa **quem está em cada ambiente** da casa, pelas câmeras que você já tem. Todo o processamento é local,
e nenhum vídeo é gravado sem você pedir.

> **Versão beta.** Usado todos os dias em uma casa só, com duas câmeras e um mini PC. Relatos de outros aparelhos são bem-vindos
> nas [issues](https://github.com/JorgeFrancisco/Reconhecimento-Facial/issues). **Não serve para abrir portas** (veja [Limite de segurança](#limite-de-segurança)).

![Aba Agora: um cartão por ambiente, com o vídeo e quem está nele](docs/agora.png)

| Ficha da pessoa | Histórico |
|---|---|
| ![Ficha da pessoa, com dados, câmera e abas](docs/pessoa.png) | ![Histórico só com texto e números](docs/historico.png) |

As imagens são de uma demonstração, com pessoas e câmeras fictícias.

## O que é preciso

- Home Assistant com loja de Apps (Home Assistant OS ou Supervised) em um aparelho **x86 de 64 bits**, Intel ou AMD. Raspberry Pi e outros ARM
  não são atendidos.
- Broker MQTT, como o App Mosquitto.
- Ao menos uma câmera com endereço RTSP. Sem RTSP, o go2rtc pode servir de ponte.
- Cerca de 3 GB de disco e de 1 a 2 GB de memória livre. Um Celeron J4125 atende duas câmeras; a placa de vídeo Intel é opcional.
- A página do App e as entidades existem em **português e em inglês**.

## Instalar no Home Assistant

1. Na loja de Apps, em **Repositórios**, adicione `https://github.com/JorgeFrancisco/Reconhecimento-Facial`
   e instale **Face Recognition** (o nome do App na loja é em inglês). São cerca de 2 GB, baixados prontos.
2. Inicie o App, abra a página dele e aceite o aviso inicial. Os modelos são baixados nessa hora. Na aba **Câmeras**, acrescente a primeira: o App testa o endereço antes de salvar.
3. Quando alguém aparecer, a aba **Pessoas** oferece o cadastro. Depois, use **Juntar amostras** para reconhecer melhor.
4. Nas automações, use o sensor `sensor.quem_esta_no_ambiente_<ambiente>`.

Mais detalhes em [Instalação completa](#2-app-do-home-assistant) e na aba **Documentação** do App.

## Três formas de uso

Um único motor, com os modelos do [uniface](https://github.com/yakhyo/uniface), é usado de três formas:

| Forma | Para que serve |
|---|---|
| **App do Home Assistant** | Informa no HA **quem está em cada ambiente** ("Ana", "Ana e Desconhecido", "Ninguém"), com uma galeria só para todas as câmeras e uma página própria para vídeo, cadastro, histórico, câmeras e ajustes |
| **[App avulso](avulso/README.pt-BR.md)** | O mesmo App e a mesma página, **sem o Home Assistant**, em um contêiner comum: login próprio, MQTT opcional e cópia diária da galeria |
| **Programa do computador** (`app.py`) | O mesmo processamento em uma janela, para testar e otimizar com webcam, câmera RTSP ou arquivo de vídeo |

Modelos usados:

| Modelo | Função |
|---|---|
| SCRFD (padrão) ou RetinaFace | Procurar rostos |
| ArcFace MobileNet | Reconhecer |
| ArcFace ResNet-50 (opcional, vem desligado) | Segundo modelo, maior, só para os rostos em dúvida |
| MiniFASNet | Prova de vida da pessoa confirmada |
| eDifFIQA, HeadPose e FaceAttribNet | Qualidade, ângulo e estado do rosto: foto e filtro do aprendizado |
| FaceMesh | Malha de 478 pontos |

## Privacidade

- Nenhum vídeo, captura ou histórico de imagens é gravado. A única exceção vem desligada: no App, a opção
  **Gravar vídeo** do Juntar amostras guarda por 1 hora o vídeo do último Juntar amostras de cada pessoa.
- De cada pessoa ficam guardados só os **embeddings** (vetores numéricos do rosto) e **uma foto**, a melhor já vista.
- O **histórico** de quem esteve em cada ambiente tem só texto e números e é apagado depois de 30 dias (o prazo é ajustável).
- O reconhecimento é todo local: nenhuma imagem sai do seu equipamento. A internet é usada na instalação e para baixar os modelos.
- A galeria de rostos (`data/`, `*gallery*.json`, `galeria*.json`) **não é versionada** (veja o `.gitignore`).
- O programa do computador registra em `data/eventos.csv` o horário, o nome e a similaridade do
  rosto principal (sem imagens), separado por `;`. Campo com `;`, aspas ou quebra de linha sai
  entre aspas, como em qualquer CSV. Para não registrar, use `--no-events`; para apagar, apague o arquivo.

## Responsabilidade de quem usa

- O rosto usado para identificar alguém é **dado pessoal sensível** (LGPD). Avise e peça o consentimento de quem mora ou trabalha no local,
  e não cadastre visitantes sem que saibam.
- Fora de casa, como em empresa ou condomínio, é preciso ter base legal e cuidar dos direitos de quem é filmado.
- No HA, só administradores abrem a página do App, porque nela é possível ver as câmeras e apagar pessoas. É preciso ter o Supervisor
  2026.10.4 ou mais novo.

## Limite de segurança

**A presença não detecta rosto falso.** Em um teste com 513 vídeos públicos, a prova de vida deixou passar 83% das tentativas de engano. Uma foto impressa ou uma tela (celular, tablet) diante da câmera
pode ser reconhecida como a pessoa, e a prova de vida da **pessoa confirmada** também pode ser enganada. Por isso, **não use o reconhecimento sozinho para abrir fechadura ou
portão, nem para desarmar alarme**: exija também algo que uma foto não tenha, como senha, chave ou
confirmação no celular. Ele serve para presença e conforto (luz, avisos, música), em que um engano não
põe a casa em risco.

## Estrutura do código

O código fica dentro da pasta do App (`ha-app/reconhecimento_facial`), porque o HA monta a
imagem só com o que está nela. Código em inglês; comentários em português. Os textos em outros idiomas ficam em `facerec/languages`.

```
ha-app/reconhecimento_facial/
  facerec/               núcleo: não sabe nada de HA, MQTT ou janela
    config.py, tuning.py   opções, valores padrão e os textos dos ajustes
    models.py, device.py   carga dos modelos e onde rodam: processador, placa de vídeo ou NPU
    hub.py, together.py    junta as câmeras (galeria e cadastro comuns) e as analisa ao mesmo tempo
    room.py                vídeos de um ambiente (um ou dois streams), iguais no App e no computador
    engine.py              motor de uma câmera: recebe quadros, mantém trilhas e presença
    tracking.py, pace.py   acompanha cada rosto entre quadros e define o ritmo da detecção
    detail_watch.py        com dois streams, quando abrir o principal e quando o leitor dele travou
    presence.py            quem está no ambiente
    confirm.py             pessoa confirmada, com regras mais rigorosas
    liveness.py            prova de vida: rosto de verdade, ou foto ou tela
    second_opinion.py      segundo modelo, para os rostos em dúvida
    enrollment.py          pessoa nova, oferta de cadastro e visitantes
    guided.py, photo_swap.py   Juntar amostras e Trocar foto
    suspect_watch.py       amostras que podem ser de outra pessoa
    exclusion.py           região de exclusão (rosto pequeno ali não conta)
    room_light.py          luz do ambiente e em que conjunto cada amostra fica
    history.py             banco do histórico e dos registros, só com texto e números
    records.py             as tabelas de registros, com o que antes ia para o log
    old_log.py             cópia única do log das versões antigas para o banco
    stats.py               resumo de cada dia, para as estatísticas
    ptz.py                 girar a câmera (ONVIF)
    render.py              recorte, cor e malha dos rostos
    gallery/               pessoas, amostras, fotos e gravação segura em disco
    vision/                câmera, movimento, luz e qualidade do rosto
  adapters/
    homeassistant/       o App: página, MQTT, Supervisor e, no modo avulso, login e cópia da galeria
    desktop/             janela do computador e extras de laboratório
  tests/                 testes (sem câmera e sem fotos de ninguém)
avulso/                  instalação sem o Home Assistant
app.py                   abre o programa do computador
```

Para rodar os testes:

```powershell
cd ha-app\reconhecimento_facial
..\..\.venv\Scripts\python -m unittest discover -s tests -t .
```

## Testes

Além dos testes automáticos, que rodam a cada mudança, estes foram feitos à parte, em um notebook com Windows e, no caso do disco cheio e das quedas de energia, em uma máquina virtual com Linux. Eles não são exaustivos.

**Falhas (janeiro de 2027).** Com o App inteiro aberto, uma câmera simulada e um cadastro de teste.

| Falha | O que foi feito | Resultado |
|---|---|---|
| Interrupção | O processo foi encerrado à força 131 vezes, durante o uso e durante a partida | Nenhuma das 887 mudanças confirmadas se perdeu, e ninguém apagado voltou |
| Queda de energia, simulada em máquina virtual | A máquina virtual foi desligada sem aviso, como se puxassem a tomada: 13 vezes durante o uso, 9 no meio da restauração de uma cópia e 14 logo depois dela | Nenhuma das 131 mudanças confirmadas se perdeu. Depois de restaurar, o cadastro ficou sempre inteiro: o de antes ou o da cópia |
| Gravação cortada | 120 cortes em pontos sorteados do diário de gravação do histórico | O histórico sempre abriu íntegro, sem os últimos registros |
| Arquivo estragado | 24 casos: lixo, cortado, vazio, sumido ou com uma página estragada | Pessoas e amostras voltaram da cópia de segurança. O histórico não tem cópia: com uma página estragada, perdeu cerca de 40 registros de 6 mil; com o arquivo cortado ou o começo destruído, recomeçou vazio |
| Disco cheio | Um disco de verdade, de 24 MB, todo cheio e quase cheio: 126 mudanças com pouco espaço, encerrando o App à força 21 vezes | Nenhum banco se estragou, e nada informado como gravado se perdeu. A página avisa quando uma mudança ainda não foi gravada; o App tenta de novo a cada minuto, e ela só se perde se o App parar antes de haver espaço |
| Restauração de cópia | Cópia diária da instalação sem o HA, restaurada sobre outro cadastro e em uma pasta vazia | Mesmas pessoas, amostras e fotos; um arquivo cortado é recusado e nada muda |
| Alterações simultâneas | O App inteiro, com 3 clientes na página e 3 tarefas internas mudando o mesmo cadastro ao mesmo tempo (cadastrar, juntar amostras, renomear, apagar, juntar um visitante a uma pessoa, suspender e restaurar amostras), encerrado à força 236 vezes | Depois de cerca de 42 mil gravações: cada pessoa com exatamente as amostras esperadas, nenhuma amostra sem dono e nenhuma com a pessoa errada |
| Interrupção em cada etapa | 16 operações do cadastro, paradas depois de cada linha do código que grava no disco: 229 estados diferentes do disco, cada um reaberto | O cadastro ficou sempre como antes ou como depois da mudança, nunca pela metade |
| Atualização de uma versão antiga | Cadastros criados com o código de 11 versões, da 1.4.8 à 1.15.1, abertos pela atual e parados depois de cada linha da conversão: 388 estados do disco. Da 1.4.8, da 1.8.0 e da 1.11.0, também com uma segunda parada durante a recuperação: 1370 estados | Mesmas pessoas, nomes, amostras, suspensões e fotos em todos |
| Restauração parada em cada etapa | Cópias feitas pela 1.9.0, pela 1.15.1 e pela versão atual, amostras devolvidas pelo `/share` e importação em uma instalação nova: 477 estados do disco | Sempre o cadastro anterior inteiro ou o da cópia inteiro. As amostras retiradas voltaram para as pessoas certas |

Esses testes encontraram oito defeitos, corrigidos na 1.15.2, na 1.15.3 e na 1.15.4. O mais grave: uma queda de energia logo depois de restaurar uma cópia podia apagar o cadastro. Se o `app.db` **e** a cópia dele se estragarem, os nomes, as câmeras e os ajustes se perdem, e as amostras ficam.

**Reconhecimento (dezembro de 2026).** Com 46.709 fotos de um acervo de família, no limiar padrão de 0,50: cerca de 0,1% das comparações entre pessoas diferentes
foram aceitas por engano, e 22,7% dos rostos não foram reconhecidos, contando os que nem foram detectados. Rosto pequeno é a causa principal. Ele é fraco com
bebês de até 2 anos. Com as suas câmeras e a sua luz, os números serão outros.

**Cadastros grandes (janeiro de 2027).** Com 20 mil pessoas e 200 mil amostras, em parte derivadas de fotos públicas: cerca de 20 ms para comparar um rosto, 740 MB
de memória e de 5 a 7 s para abrir o cadastro.

**Backup do Home Assistant:** com o App ligado, 28 de 60 cópias feitas com o cadastro mudando sem parar trouxeram sem amostras alguém cadastrado ou alterado naquele momento. Quem não estava mudando veio sempre inteiro.
Por isso, a partir da 1.15.4, o Home Assistant desliga o App durante o backup e o liga de novo em seguida. Backups anteriores podem ter esse problema.

**Não foi testado:** queda de energia em um computador de verdade (alguns discos dizem que gravaram antes de gravar mesmo), restauração de um backup do Home Assistant e outras casas, câmeras e redes.

O histórico de versões do App está em `ha-app/reconhecimento_facial/CHANGELOG.pt-BR.md` (o HA mostra
as novidades, em inglês, no aviso de atualização).

---

## 1. Programa do computador (`app.py`)

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
winget install Gyan.FFmpeg                                       # leitor das câmeras de rede (o mesmo do App)
.venv\Scripts\python app.py                                     # última câmera escolhida (ou a webcam 0)
.venv\Scripts\python app.py --camera Sala                       # câmera de data/cameras.txt pelo nome
.venv\Scripts\python app.py --source rtsp://IP:8554/sala_sub     # câmera de rede pelo endereço
.venv\Scripts\python app.py --source video.mp4                   # arquivo de vídeo
```

As câmeras de rede são lidas pelo ffmpeg, como no App (no Windows, decodificando no processador).

**Câmeras de rede:** uma por linha em `data/cameras.txt`, `Nome=rtsp://...`. Com dois streams,
como a opção `detect_source` do App: `Nome=principal | secundário`. O arquivo é criado com
exemplos comentados e fica fora do git, como a galeria (ele pode ter senhas).

**Escolher a câmera com o programa aberto:** a tecla `c` abre a lista com as webcams do computador
e as câmeras de `cameras.txt`. O número escolhe, e a troca é na hora: quem estava na câmera
anterior sai do ambiente. A escolha fica em `data/camera_atual.txt` e vale na próxima vez que o
programa abrir sem `--source`.

**Igual ao HA:** o programa usa o mesmo código do App para ler os vídeos do ambiente (um ou dois
streams, abrindo o principal só quando precisa), com o detector retangular nas câmeras de rede e
o mesmo resumo de minuto no log. Os ajustes vêm de `options.json` na pasta de dados, se existir
(as opções do App copiadas do HA, sem as câmeras); senão, os padrões. Para testar com a galeria e
as opções do HA, copie-as para uma pasta própria (fora do git, como `data-ha/`) e abra com
`--data data-ha`.

**Placa de vídeo (tecla `g`):** os modelos que procuram e reconhecem rostos rodam no processador (padrão). A tecla
liga e desliga a placa de vídeo, e `--device` escolhe onde abrir: `cpu`, `gpu` (Intel), `nvidia` ou `npu`. A primeira
resposta é comparada com a do processador; se diferir demais, ou se a placa falhar, o modelo volta sozinho a ele. No
App do HA, a placa é ligada na opção **Usar a placa de vídeo**, na aba Ajustes.

**Ritmo (tecla `r`):** o modo **HA** (padrão) analisa no ritmo do App, com a mesma economia
quando o ambiente está vazio ou calmo, e é o que vale para medir e otimizar. O modo **notebook**
(ou `--notebook`) analisa toda imagem que chega, sem economia: o vídeo fica mais fluido, mas gasta
mais CPU e deixa de representar o HA.

É o mesmo motor do App: acompanha cada rosto, dá o nome com margem sobre a segunda pessoa
mais parecida (senão, "Incerto"), oferece o cadastro de pessoas novas (só com foto aceitável)
e aprende só com rostos bons. A galeria e as fotos ficam em `data/` (outra pasta com `--data`),
separadas da galeria do HA. Uma galeria do programa antigo (formato de antes da versão 0.7) é
deixada de lado, renomeada, e o programa começa com a galeria vazia.

O programa abre só com o painel de informações: o nome de cada rosto, quem está no ambiente, a
oferta de cadastro (quando houver) e quantos IDs há na galeria. Os outros painéis são ligados
pelas teclas. O título do painel do rosto mostra as análises por segundo, o modo e o tempo de
processamento de cada análise.

Teclas:

| Tecla | O que faz |
|---|---|
| `v` | Vídeo com um quadrado e o nome em cada rosto, como o painel do HA (`--video` abre ligado) |
| `1` | Rosto principal ampliado (`--face`) |
| `2` | Malha facial; desligada, nem é calculada (`--mesh`) |
| `b` | Aviso de rosto coberto (máscara, mão na boca), só informação; custa ~20 ms por análise e confunde rosto de lado com coberto (`--covered`) |
| `m` | Modo de desenho da malha (com ela ligada, tecla `2`) |
| `r` | Ritmo: modo HA ou notebook |
| `g` | Liga e desliga a placa de vídeo nos modelos de rosto (`--device` escolhe qual) |
| `c` | Escolhe a câmera |
| `n` | Dá nome: cadastra a pessoa nova (quando o painel mostra a oferta) ou renomeia o rosto reconhecido (Enter salva, Esc cancela) |
| `q` ou Esc | Sai |

Modelos extras de laboratório (desligados por padrão; cada um só é carregado quando ligado):

| Tecla | Opção | Modelo | O que mostra |
|---|---|---|---|
| `3` | `--gaze` | MobileGaze | Seta e ângulos da direção do olhar |
| `4` | `--state` | FaceAttribNet | Olhos abertos/fechados, óculos, óculos escuros, máscara |
| `5` | `--landmark106` | Landmark106 | 106 pontos do rosto (azul) |
| `6` | `--pipnet` | PIPNet | 98 pontos do rosto (rosa) |
| `7` | `--emotion` | Emotion | Emoção (neutro, feliz, triste, surpresa, medo, nojo, raiva) |
| `8` | `--age` | AgeGender | Idade estimada e gênero |
| `9` | `--fairface` | FairFace | Faixa de idade, gênero e etnia estimada |

A emoção usa PyTorch (opcional): `.venv\Scripts\python -m pip install torch --index-url https://download.pytorch.org/whl/cpu`. Idade, gênero e etnia são estimativas e erram com frequência.

Outras opções (`app.py --help`): `--detect-source` (secundário de uma câmera passada por
`--source`), `--threshold`, `--margin`, `--learn-threshold`, `--threads`, `--detector`
(`scrfd` ou `retinaface`; valem por cima de `options.json`), `--det-size`, `--no-events`, `--rename ID NOME`, `--delete ID...`,
`--suspects` (amostras suspeitas e suspensas), `--restore` (devolve uma suspensa),
`--different ID ID` (confirma que dois IDs parecidos são pessoas diferentes), `--undo-different ID ID`,
`--snapshot arquivo.png`.

---

## 2. App do Home Assistant (`ha-app/reconhecimento_facial`)

### Arquitetura

```
Câmera RTSP ─┬─ principal (3 MP) ─────────────────────► App Reconhecimento Facial ─► MQTT ─► Home Assistant
             └─ secundário ─► go2rtc (sala_sub) ─┬───►  detecção no secundário,    (Mosquitto)  sensores e
                              só repassa         └───►  reconhecimento no principal              interruptores
```

- **Dois streams:** o App acha e acompanha os rostos no **secundário** (leve, sempre aberto) e
  reconhece no recorte do rosto no **principal**, que só fica aberto quando há movimento, rosto
  ou alguém no ambiente. Com um stream só, o mesmo vídeo faz tudo.
- O **go2rtc** só repassa o secundário (sem converter), para a câmera mandar esse stream uma vez
  só, mesmo com outro programa lendo o mesmo vídeo. Câmera sem RTSP (como as Xiaomi) pode entrar pelo go2rtc.
- O secundário de preferência na proporção do principal (16:9, por exemplo 640x360); se vier
  achatado (640x480), o App estica de volta.
- As entidades são criadas por **MQTT discovery**, sem configuração manual no HA.
- Várias câmeras (uma por ambiente) são analisadas pelo mesmo App, com uma galeria só.
- **Placa de vídeo Intel:** o vídeo das câmeras é decodificado nela, quando há uma. Os modelos de rosto também podem usá-la, com
  a opção **Usar a placa de vídeo** (vem desligada). Se ela falhar, o App volta sozinho ao processador.

### Página do App

Abre pelo menu lateral do HA, com o login dele.

| Aba | O que tem |
|---|---|
| **Agora** | Quem está em cada ambiente, vídeo ao vivo, luminosidade e botões para girar a câmera |
| **Pessoas** | Pessoa nova, ficha de cada pessoa (Juntar amostras, Trocar foto, Renomear, Amostras e Apagar), amostras suspeitas e pares parecidos |
| **Histórico** | Quem esteve em cada ambiente, passagens e trocas de luz |
| **Estatísticas** | Passagens, tempo com alguém em cada ambiente, quanto cada pessoa é reconhecida e o consumo do App, por dia, 7 ou 30 dias |
| **Câmeras** | Acrescentar, testar e editar câmeras, os interruptores de cada uma e a região de exclusão |
| **Ajustes** | Limiares, ritmo, modelos e prazo do histórico |

### Entidades criadas no HA

Cada câmera vira um
dispositivo do ambiente, que pode ser posto na área dele. A tabela mostra a Sala; um
Escritório ganha `sensor.quem_esta_no_ambiente_escritorio` e assim por diante. O HA recebe só o que serve às automações: vídeo,
cadastro, galeria, histórico, câmeras e ajustes ficam na página do App.

| Entidade | O que é |
|---|---|
| `sensor.quem_esta_no_ambiente_sala` | Nomes de quem está no ambiente ("Alguém não identificado" se viu um rosto sem conseguir dar o nome, ou "Ninguém"); "Erro na análise" ou "Sem câmera" quando o App não consegue ver o ambiente, e o atributo `erro` traz o motivo |
| `sensor.pessoa_confirmada_no_ambiente_sala` | Quem foi reconhecido com regras mais rigorosas (de frente, vários quadros, prova de vida); os atributos trazem a confiança (a menor semelhança, de 0 a 100), o horário, a prova de vida e a última confirmação |
| `switch.reconhecimento_sala` | Liga e desliga o reconhecimento naquele ambiente; desligado, o vídeo é fechado |
| `switch.confirmar_pessoas_sala` | Liga e desliga a pessoa confirmada naquele ambiente (começa ligado) |
| `binary_sensor.regiao_de_exclusao_invalida_sala` | Ligado quando a região de exclusão está há 2 minutos sem ser válida; volta ao normal ao apertar **Revalidar região** na página do App, ou quando o App reconhece o lugar |
| `switch.reconhecimento_facial_geral` | Liga e desliga todas as câmeras |
| `binary_sensor.pessoa_nova_para_cadastrar` | Liga quando há uma pessoa nova, com foto aceitável, para cadastrar |

### Como funciona

- **Acompanhamento:** cada rosto é seguido entre quadros; o reconhecimento usa a **média**
  dos últimos quadros da mesma pessoa (cancela o ruído de quadros ruins).
- **Margem entre pessoas:** só dá um nome quando a semelhança com essa pessoa é claramente maior
  que com qualquer outra; na dúvida, "Incerto".
- **Aprendizado:** quando o reconhecimento é seguro, a média dos últimos quadros bons é guardada
  como nova amostra da pessoa (no máximo a cada 15 s), melhorando com o ângulo e a luz da câmera.
  Só aprende com rosto grande, de frente, nítido, descoberto e sem óculos escuros.
- **Duas pessoas se cruzando:** um rosto bom que aparece no lugar de outro e não se parece com
  ele vira outra trilha e não herda o nome de quem estava ali.
- **Galeria segura:** um banco para nomes e ajustes (`app.db`) e outro para as amostras (`samples.db`), cada um com cópia ao lado. Uma
  gravação entra inteira ou não entra. Formatos antigos são convertidos sozinhos, e um arquivo ilegível é guardado, não apagado.
- **Segundo modelo na dúvida** (vem desligado): um modelo maior confere os rostos em que o primeiro achou alguém parecido, mas sem
  certeza. Ele pode confirmar esse nome, nunca dar o de outra pessoa.
- **Amostras por ângulo e luz:** cada pessoa tem conjuntos separados para rosto de frente, à direita e à esquerda, com
  luminosidade normal e com luminosidade baixa.
- **Amostras suspeitas:** o App avisa quando uma amostra parece ser de outra pessoa e, com evidência forte, a suspende sem apagar.
- **Região de exclusão:** marca na imagem um lugar onde rosto pequeno não conta, como uma tela que passa fotos.
- **Pessoa nova:** um desconhecido acompanhado por alguns segundos passa a juntar amostras, e
  a oferta de cadastro aparece **assim que houver uma foto aceitável** dele; ela não tem prazo:
  fica até aparecer outra pessoa depois que ele saiu de vista, e outra pessoa nova tem
  prioridade. Se alguém já cadastrado aparece no mesmo ambiente e a "pessoa nova" se parece com ele, era essa pessoa num
  quadro ruim e a oferta é cancelada. Se ninguém der nome, ele fica guardado como "Visitante"
  (amostras + melhor foto) e a oferta reaparece quando ele voltar.
- **Cadastro fraco:** quem tem menos de 3 amostras (cadastro feito por outra câmera, por
  exemplo) pode ser completado pela câmera: quem se parece com essa pessoa junta amostras como
  pessoa nova, e digitando o nome dela as amostras vão para o ID que já existe. Ou, a pedido,
  o botão *Juntar amostras* guarda, pelo tempo escolhido (30 s no início), os rostos bons de quem está sozinho na frente
  da câmera no ID escolhido (cadastro guiado).
- **Passagens:** cada rosto que sai de vista vira uma linha no histórico da página
  com quem era ou por que não foi reconhecido, a semelhança com cada pessoa e o que houve com
  o aprendizado. Só texto, nenhuma imagem.
- **Luz:** a página diz se a câmera vê luminosidade normal, luminosidade baixa ou infravermelho, e o histórico guarda a hora de
  cada troca.
- **Melhor foto:** nota de 0 a 1000 que multiplica tamanho, nitidez, luz, contraste e estar
  de frente, ajustada pela pose da cabeça, pela qualidade do rosto (eDifFIQA) e por olhos
  abertos; não troca fotos logo depois de a luz mudar.
- **Só cadastra com foto:** um ID novo só é criado com foto **aceitável** (nota 120 ou mais) ou
  **boa** (400 ou mais). A foto é substituída automaticamente quando aparece uma melhor.
- **Economia:** com o ambiente vazio, o App procura rostos 2 vezes por segundo e, com tudo parado, vai espaçando até 1 vez a cada 5 s;
  qualquer mudança na imagem o faz procurar na hora. Movimento ou rosto ativam o modo rápido (até 4 quadros por segundo) por
  alguns segundos. Quem já foi reconhecido só é conferido de novo a cada 2 s, e com todos reconhecidos e nada se mexendo a
  detecção cai para 1 vez por segundo.

### Instalação no Home Assistant

Para instalar sem o Home Assistant, veja [avulso](avulso/README.pt-BR.md).

1. (Opcional, com dois streams) Instale o App **go2rtc** (repositório
   `https://github.com/AlexxIT/hassio-addons`) e crie um stream que só repassa o secundário:

   ```yaml
   streams:
     sala_sub:
       - rtsp://usuario:senha@IP:554/cam/realmonitor?channel=1&subtype=1
   ```

   No App, o endereço do **vídeo leve** (`detect_source`) aponta para `rtsp://172.30.32.1:8554/sala_sub` (o go2rtc visto de
   dentro do HA), e o **principal** (`source`), direto para a câmera.

2. Na loja de Apps do Home Assistant, em **Repositórios**, adicione
   `https://github.com/JorgeFrancisco/Reconhecimento-Facial` e instale **Face Recognition**.
   Cada versão nova publicada aqui aparece como atualização no HA.

   Para trocar de instalação sem perder a galeria e as fotos: ligue a opção
   `export_gallery` (**Exportar galeria para o /share**) na instalação antiga e reinicie (copia tudo para
   `/share/reconhecimento_facial`). A instalação nova, ainda sem galeria, importa essa cópia
   sozinha ao iniciar. A instalação antiga apaga a cópia depois de 24 horas, desde que continue ligada; se
   for removê-la antes, apague a pasta do `/share` depois de conferir.
3. Instale também o broker MQTT (Mosquitto), se ainda não tiver. Inicie o App e acrescente as câmeras na aba **Câmeras** da página dele.
   As opções do App no HA são só um atalho para a primeira vez: depois disso, câmeras e ajustes são mudados na página.
4. Em Configurações > Dispositivos, ponha cada dispositivo "Reconhecimento Facial - <ambiente>" na
   área do ambiente.

A documentação das opções fica em [DOCS.pt-BR.md](ha-app/reconhecimento_facial/DOCS.pt-BR.md) e, em inglês, na aba **Documentação** do App.

---

## Licença

O código é disponível e gratuito para **uso não comercial**, pela [PolyForm Noncommercial License 1.0.0](LICENSE)
([tradução não oficial](LICENSE.pt-BR.md)). Uso pessoal é permitido. Uso comercial precisa de uma licença à parte, que pode ser pedida pelo
[repositório](https://github.com/JorgeFrancisco/Reconhecimento-Facial).

**Os modelos de rosto são de terceiros**, não fazem parte deste projeto, e os principais são liberados só para pesquisa não comercial. Veja os
termos de cada um em [TERCEIROS.md](TERCEIROS.md).
