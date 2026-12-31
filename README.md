# Reconhecimento Facial

Reconhecimento facial com [uniface](https://github.com/yakhyo/uniface) para o Home Assistant,
com um único motor usado em dois lugares:

1. **App (add-on) do Home Assistant**: lê uma ou mais câmeras RTSP e informa no HA **quem está em
   cada ambiente** ("Ana", "Ana e Desconhecido", "Ninguém"), com uma galeria só e cadastro de
   pessoas pelo próprio HA.
2. **Programa do computador** (`app.py`): o mesmo processamento com uma janela, para testar e
   otimizar no notebook (webcam, câmera RTSP ou arquivo de vídeo) antes de levar para o HA. Com as
   opções do App copiadas do HA, ele lê os mesmos streams, no mesmo ritmo e com os mesmos ajustes.

Modelos usados: RetinaFace (detecção), ArcFace (reconhecimento), eDifFIQA (qualidade do rosto),
HeadPose e FaceAttribNet (foto e filtro do aprendizado) e FaceMesh (malha de 478 pontos).

## Privacidade

- Nenhum vídeo, captura ou histórico de imagens é gravado. A única exceção vem desligada: no App do HA, o interruptor
  **Gravar vídeo do Juntar amostras** guarda por 1 hora o vídeo do último Juntar amostras de cada pessoa.
- Só ficam guardados os **embeddings** (vetores numéricos dos rostos) e **uma foto por pessoa**,
  a melhor já vista.
- A galeria de rostos (`data/`, `*gallery*.json`, `galeria*.json`) **não é versionada** (veja o `.gitignore`).
- O programa do computador registra em `data/eventos.csv` o horário, o nome e a similaridade do
  rosto principal (sem imagens), separado por `;`. Campo com `;`, aspas ou quebra de linha sai
  entre aspas, como em qualquer CSV. Para não registrar, use `--no-events`; para apagar, apague o arquivo.

## Limite de segurança

**A presença não detecta rosto falso.** Uma foto impressa ou uma tela (celular, tablet) diante da câmera
pode ser reconhecida como a pessoa. Por isso, **não use o reconhecimento sozinho para abrir fechadura ou
portão, nem para desarmar alarme**: exija também algo que uma foto não tenha, como senha, chave ou
confirmação no celular. Ele serve para presença e conforto (luz, avisos, música), em que um engano não
põe a casa em risco.

## Estrutura do código

O código fica dentro da pasta do App (`ha-app/reconhecimento_facial`), porque o HA monta a
imagem só com o que está nela. Código em inglês; comentários e textos em português.

```
facerec/                 núcleo: não sabe nada de HA, MQTT ou janela
  config.py              opções e valores padrão
  models.py              carga dos modelos com CPU limitada
  hub.py                 junta as câmeras: galeria e cadastro comuns, comandos (cadastrar, renomear)
  room.py                vídeos de um ambiente (um ou dois streams) e resumo de minuto, iguais no HA e no computador
  engine.py              motor de uma câmera: recebe quadros, mantém trilhas e presença
  room_light.py          luz do ambiente e em que conjunto cada amostra fica
  exclusion.py           região de exclusão (rosto pequeno ali não conta)
  pace.py                ritmo da detecção (rápido com movimento, devagar com o ambiente parado)
  detail_watch.py        com dois streams, quando abrir o principal e quando o leitor dele travou
  tracking.py            acompanha cada rosto entre quadros
  enrollment.py          pessoa nova, oferta de cadastro e visitantes
  presence.py            quem está no ambiente
  render.py              painéis de imagem (lista com a malha, galeria)
  gallery/               pessoas, amostras, fotos e gravação segura em disco
  vision/                câmera, movimento/luz e qualidade do rosto
adapters/
  homeassistant/         App do HA: MQTT discovery, Supervisor, /share
  desktop/               janela do computador e extras de laboratório
tests/                   testes do núcleo (sem câmera e sem fotos de ninguém)
```

Para rodar os testes:

```powershell
cd ha-app\reconhecimento_facial
..\..\.venv\Scripts\python -m unittest discover -s tests -t .
```

O histórico de versões do App está em `ha-app/reconhecimento_facial/CHANGELOG.md` (o HA mostra
as novidades no aviso de atualização).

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
| `c` | Escolhe a câmera |
| `n` | Dá nome: cadastra a pessoa nova (quando o painel mostra a oferta) ou renomeia o rosto reconhecido (Enter salva, Esc cancela) |
| `q` | Sai |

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
             └─ secundário ─► go2rtc (sala_sub) ─┬───►  detecção no secundário,    (Mosquitto)  sensores, câmeras,
                              só repassa         └───►  reconhecimento no principal              botão de cadastro
                                                   vídeo do card no HA
```

- **Dois streams:** o App acha e acompanha os rostos no **secundário** (leve, sempre aberto) e
  reconhece no recorte do rosto no **principal**, que só fica aberto quando há movimento, rosto
  ou alguém no ambiente. Com um stream só, o mesmo vídeo faz tudo.
- O **go2rtc** só repassa o secundário (sem converter), para a câmera mandar esse stream uma vez
  só, ao App e ao vídeo do card no HA. Câmera sem RTSP (como as Xiaomi) pode entrar pelo go2rtc.
- O secundário de preferência na proporção do principal (16:9, por exemplo 640x360); se vier
  achatado (640x480), o App estica de volta.
- O App publica tudo por **MQTT discovery**, sem configuração manual no HA.
- Várias câmeras (uma por ambiente) são analisadas pelo mesmo App, com uma galeria só.

### Entidades criadas no HA

Cada câmera (opção **Câmeras**: `room`, `source` e, opcional, `article` "a"/"o") vira um
dispositivo do ambiente, que pode ser posto na área dele. A tabela mostra a Sala; um
Escritório ganha `sensor.quem_esta_no_escritorio`, `sensor.escritorio_vazio_em` e assim por diante.
O cadastro, a galeria e a troca de nomes ficam no dispositivo comum e valem para todas as câmeras.

| Entidade | O que é |
|---|---|
| `sensor.quem_esta_na_sala` | Nomes de quem está no ambiente ("Alguém não identificado" se viu um rosto sem conseguir dar o nome, ou "Ninguém"); "Erro na análise" ou "Sem câmera" quando o App não consegue ver o ambiente, e o atributo `erro` traz o motivo |
| `sensor.pessoa_confirmada_na_sala` | Quem foi reconhecido com regras mais rigorosas (de frente, vários quadros, prova de vida); os atributos trazem horário, prova de vida e a última confirmação |
| `sensor.confianca_da_pessoa_confirmada_na_sala` | A menor semelhança dos quadros da confirmação, de 0 a 100 (não é porcentagem de certeza) |
| `switch.confirmar_pessoas_sala` | Liga e desliga a pessoa confirmada naquele ambiente (começa ligado) |
| `sensor.angulo_do_rosto_sala` | Quem está na imagem agora e o ângulo do rosto (de frente, virado ou de perfil), com o interruptor abaixo ligado |
| `switch.medir_angulo_do_rosto_sala` | Põe no log e nos atributos das Passagens o ângulo do rosto em graus, para entender por que alguém não foi reconhecido (começa desligado; usa um pouco mais de processador) |
| `switch.usar_sensor_de_movimento_sala` | Usa o sensor de movimento da câmera para acelerar ou espaçar a busca por rostos (só para câmera com `motion_entity`; começa ligado) |
| `binary_sensor.regiao_de_exclusao_invalida_sala` | Ligado quando a região de exclusão está há 2 minutos sem ser válida; volta ao normal ao apertar **Revalidar região** na página do App, ou quando o App reconhece o lugar |
| `sensor.sala_vazia_em` | `agora` enquanto o rosto aparece; depois contagem `mm:ss` até "Ninguém" |
| `camera.fotos_quem_esta_na_sala` | Lista de quem está no ambiente: foto (a melhor de cada um), nome e ID; sem imagem com a foto e a malha desligadas |
| `switch.marcar_rostos_no_video_sala` | Liga os quadrados sobre os rostos no vídeo do painel (começa desligado) |
| `sensor.rostos_no_video_sala` | Quantos rostos o detector acha agora; o atributo `rostos` traz a caixa de cada um em % da imagem (`[x, y, largura, altura]`), só com o interruptor acima ligado |
| `switch.malha_facial_sala` | Põe na lista o rosto ao vivo (no lugar da foto) e a malha facial, a semelhança e se está na imagem agora (só calculada quando ligado) |
| `binary_sensor.pessoa_nova_para_cadastrar` | Liga quando há uma pessoa nova, com foto aceitável, para cadastrar |
| `camera.rosto_da_pessoa_nova`, `text.nome_para_cadastrar`, `button.cadastrar_pessoa` | Cadastro da pessoa nova |
| `sensor.cadastro_de_rosto` | Situação do cadastro |
| `sensor.reconhecimento_facial_pessoas_cadastradas` | Quantos IDs há na galeria; o atributo `cadastrados` traz nome, ID, amostras, foto e data de cada um |
| `camera.reconhecimento_facial_galeria_de_cadastrados` | Grade com a foto, o nome e o ID de cada cadastrado |
| `select.reconhecimento_facial_id_para_editar`, `text.reconhecimento_facial_novo_nome_do_id`, `button.reconhecimento_facial_renomear_id` | Troca o nome de um ID pelo HA (o ID continua o mesmo) |
| `button.reconhecimento_facial_apagar_id`, `text.reconhecimento_facial_nome_para_apagar` | Apaga o ID escolhido, sem reiniciar o App (quem tem nome só sai com ele digitado) |
| `select.reconhecimento_facial_pessoa_certa`, `button.reconhecimento_facial_e_esta_pessoa` | O visitante escolhido era essa pessoa: apaga o visitante, sem passar nada para ela |
| `sensor.reconhecimento_facial_apagar_id_resultado` | Resultado dos dois botões acima |
| `sensor.reconhecimento_facial_edicao_de_nomes` | Resultado da última troca de nome |
| `sensor.reconhecimento_facial_juntar_amostras_resultado` | Andamento e resultado do *Juntar amostras do ID* (cadastro guiado) |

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
- **Galeria segura:** gravação atômica, cópia da versão anterior (`gallery.json.bak`) e conversão
  automática de formatos antigos; arquivo ilegível nunca é apagado.
- **Pessoa nova:** um desconhecido acompanhado por alguns segundos passa a juntar amostras, e
  a oferta de cadastro aparece **assim que houver uma foto aceitável** dele; ela não tem prazo:
  fica até aparecer outra pessoa depois que ele saiu de vista, e outra pessoa nova tem
  prioridade. Se alguém já cadastrado aparece no mesmo ambiente e a "pessoa nova" se parece com ele, era essa pessoa num
  quadro ruim e a oferta é cancelada. Se ninguém der nome, ele fica guardado como "Visitante"
  (amostras + melhor foto) e a oferta reaparece quando ele voltar.
- **Cadastro fraco:** quem tem menos de 3 amostras (cadastro feito por outra câmera, por
  exemplo) pode ser completado pela câmera: quem se parece com essa pessoa junta amostras como
  pessoa nova, e digitando o nome dela as amostras vão para o ID que já existe. Ou, a pedido,
  o botão *Juntar amostras do ID* guarda por 30 s os rostos bons de quem está sozinho na frente
  da câmera no ID escolhido (cadastro guiado).
- **Passagens:** cada rosto que sai de vista vira uma linha no sensor *Passagens* (e no log)
  com quem era ou por que não foi reconhecido, a semelhança com cada pessoa e o que houve com
  o aprendizado. Só texto, nenhuma imagem.
- **Luz:** o sensor *Luz na Sala* (um por ambiente) diz se a câmera vê luminosidade normal, baixa luminosidade ou
  infravermelho, e o histórico do HA guarda a hora de cada troca.
- **Melhor foto:** nota de 0 a 1000 que multiplica tamanho, nitidez, luz, contraste e estar
  de frente, ajustada pela pose da cabeça, pela qualidade do rosto (eDifFIQA) e por olhos
  abertos; não troca fotos logo depois de a luz mudar.
- **Só cadastra com foto:** um ID novo só é criado com foto **aceitável** (nota 120 ou mais) ou
  **boa** (400 ou mais). A foto é substituída automaticamente quando aparece uma melhor.
- **Economia:** com o ambiente vazio, detecta 2 vezes por segundo; movimento ou rosto ativam o
  modo rápido (até 4 quadros por segundo) por alguns segundos. Quem já foi reconhecido só é
  conferido de novo a cada 2 s, e com todos reconhecidos e nada se mexendo a detecção cai
  para 1 vez por segundo.

### Instalação

1. (Opcional, com dois streams) Instale o App **go2rtc** (repositório
   `https://github.com/AlexxIT/hassio-addons`) e crie um stream que só repassa o secundário:

   ```yaml
   streams:
     sala_sub:
       - rtsp://usuario:senha@IP:554/cam/realmonitor?channel=1&subtype=1
   ```

   No App, `detect_source` aponta para `rtsp://172.30.32.1:8554/sala_sub` (o go2rtc visto de
   dentro do HA) e `source` direto para o principal da câmera.

2. Na loja de Apps do Home Assistant, em **Repositórios**, adicione
   `https://github.com/JorgeFrancisco/Reconhecimento-Facial` e instale **Reconhecimento Facial**.
   Cada versão nova publicada aqui aparece como atualização no HA.

   Para trocar de instalação sem perder a galeria e as fotos: ligue a opção
   `export_gallery` (**Exportar galeria para o /share**) na instalação antiga e reinicie (copia tudo para
   `/share/reconhecimento_facial`). A instalação nova, ainda sem galeria, importa essa cópia
   sozinha ao iniciar. A instalação antiga apaga a cópia depois de 24 horas, desde que continue ligada; se
   for removê-la antes, apague a pasta do `/share` depois de conferir.
3. Ajuste as opções e inicie: em **Câmeras**, um ambiente por linha (`room` e o endereço RTSP em
   `source`); os limiares podem ficar no padrão. É preciso ter o broker MQTT (Mosquitto) instalado.
4. Em Configurações > Dispositivos, ponha cada dispositivo "Reconhecimento Facial - <ambiente>" na
   área do ambiente.

A documentação das opções aparece na aba **Documentação** do App (`DOCS.md`).
