# Reconhecimento Facial

Reconhecimento facial com [uniface](https://github.com/yakhyo/uniface) para o Home Assistant,
com um único motor usado em dois lugares:

1. **App (add-on) do Home Assistant**: lê uma ou mais câmeras RTSP e informa no HA **quem está em
   cada cômodo** ("Ana", "Ana e Desconhecido", "Ninguém"), com uma galeria só e cadastro de
   pessoas pelo próprio HA.
2. **Programa do computador** (`app.py`): o mesmo motor com uma janela, para testar no notebook
   (webcam, câmera RTSP ou arquivo de vídeo) antes de levar para o HA.

Modelos usados: RetinaFace (detecção), ArcFace (reconhecimento), eDifFIQA (qualidade do rosto),
HeadPose e FaceAttribNet (foto e filtro do aprendizado) e FaceMesh (malha de 478 pontos).

## Privacidade

- Nenhum vídeo, captura ou histórico de imagens é gravado.
- Só ficam guardados os **embeddings** (vetores numéricos dos rostos) e **uma foto por pessoa**,
  a melhor já vista.
- A galeria de rostos (`data/`, `*gallery*.json`, `galeria*.json`) **não é versionada** (veja o `.gitignore`).
- O programa do computador registra em `data/eventos.csv` o horário, o nome e a similaridade do
  rosto principal (sem imagens), separado por `;`. Campo com `;`, aspas ou quebra de linha sai
  entre aspas, como em qualquer CSV. Para não registrar, use `--no-events`; para apagar, apague o arquivo.

## Estrutura do código

O código fica dentro da pasta do App (`ha-app/reconhecimento_facial`), porque o HA monta a
imagem só com o que está nela. Código em inglês; comentários e textos em português.

```
facerec/                 núcleo: não sabe nada de HA, MQTT ou janela
  config.py              opções e valores padrão
  models.py              carga dos modelos com CPU limitada
  hub.py                 junta as câmeras: galeria e cadastro comuns, comandos (cadastrar, renomear)
  engine.py              motor de uma câmera: recebe quadros, mantém trilhas e presença
  tracking.py            acompanha cada rosto entre quadros
  enrollment.py          pessoa nova, oferta de cadastro e visitantes
  presence.py            quem está no cômodo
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
.venv\Scripts\python app.py                                     # última câmera escolhida (ou a webcam 0)
.venv\Scripts\python app.py --source rtsp://IP:8554/sala_h264    # câmera de rede
.venv\Scripts\python app.py --source video.mp4                   # arquivo de vídeo
```

**Escolher a câmera com o programa aberto:** a tecla `c` abre a lista com as webcams do computador
e as câmeras de rede de `data/cameras.txt` (uma por linha, `Nome=rtsp://...`; o arquivo é criado
com exemplos comentados e fica fora do git, como a galeria). O número escolhe, e a troca é na
hora: quem estava na câmera anterior sai do cômodo. A escolha fica em `data/camera_atual.txt`
e vale na próxima vez que o programa abrir sem `--source`.

É o mesmo motor do App: acompanha cada rosto, dá o nome com margem sobre a segunda pessoa
mais parecida (senão, "Incerto"), oferece o cadastro de pessoas novas (só com foto aceitável)
e aprende só com rostos bons. A galeria e as fotos ficam em `data/` (outra pasta com `--data`),
separadas da galeria do HA. Uma galeria do programa antigo (formato de antes da versão 0.7) é
deixada de lado, renomeada, e o programa começa com a galeria vazia.

O painel da direita mostra o nome de cada rosto, quem está no cômodo, a oferta de cadastro
(quando houver) e quantos IDs há na galeria. Só no computador, um rosto coberto (máscara, mão
na boca) mostra o aviso **"rosto coberto (87%)"**; isso é só informação e não muda o
reconhecimento.

Teclas: `q` sair, `c` escolhe a câmera, `1` mostra/esconde o rosto, `2` mostra/esconde a malha (escondida, nem é
calculada), `m` modo da malha, `n` dá nome: cadastra a pessoa nova (quando o painel mostra a
oferta) ou renomeia o rosto reconhecido (Enter salva, Esc cancela).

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

Outras opções (`app.py --help`): `--threshold`, `--margin`, `--learn-threshold`, `--threads`,
`--det-size`, `--no-face`, `--no-mesh`, `--no-events`, `--rename ID NOME`, `--delete ID...`,
`--snapshot arquivo.png`.

---

## 2. App do Home Assistant (`ha-app/reconhecimento_facial`)

### Arquitetura

```
Câmera (ex.: Xiaomi C200) ─► go2rtc (App)        ─► App Reconhecimento Facial ─► MQTT ─► Home Assistant
                              preload: sala            RetinaFace + ArcFace          (Mosquitto)  sensores, câmeras,
                              sala_ia (H.264, 5 fps)   + acompanhamento de rostos                 botão de cadastro
```

- O **go2rtc** mantém uma única conexão com a câmera (`preload`) e entrega um stream leve
  (`sala_ia`: H.264, 1280 px, 5 fps) para o App. Ele não é obrigatório: uma câmera RTSP com
  substream H.264 pode ir direto no App.
- O App publica tudo por **MQTT discovery**, sem configuração manual no HA.
- Várias câmeras (uma por cômodo) são analisadas pelo mesmo App, com uma galeria só.

### Entidades criadas no HA

Cada câmera (opção **Câmeras**: `room`, `source` e, opcional, `article` "a"/"o") vira um
dispositivo do cômodo, que pode ser posto na área dele. A tabela mostra a Sala; um
Escritório ganha `sensor.quem_esta_no_escritorio`, `sensor.escritorio_vazio_em` e assim por diante.
O cadastro, a galeria e a troca de nomes ficam no dispositivo comum e valem para todas as câmeras.

| Entidade | O que é |
|---|---|
| `sensor.quem_esta_na_sala` | Nomes de quem está no cômodo (ou "Ninguém") |
| `sensor.sala_vazia_em` | `agora` enquanto o rosto aparece; depois contagem `mm:ss` até "Ninguém" |
| `camera.fotos_quem_esta_na_sala` | Lista de quem está no cômodo: foto (a melhor de cada um), nome e ID |
| `switch.marcar_rostos_no_video_sala` | Liga os quadrados sobre os rostos no vídeo do painel (começa desligado) |
| `sensor.rostos_no_video_sala` | Quantos rostos o detector acha agora; o atributo `rostos` traz a caixa de cada um em % da imagem (`[x, y, largura, altura]`), só com o interruptor acima ligado |
| `switch.malha_facial_sala` | Põe na lista o rosto ao vivo (no lugar da foto) e a malha facial, a semelhança e se está na imagem agora (só calculada quando ligado) |
| `binary_sensor.pessoa_nova_para_cadastrar` | Liga quando há uma pessoa nova, com foto aceitável, para cadastrar |
| `camera.rosto_da_pessoa_nova`, `text.nome_para_cadastrar`, `button.cadastrar_pessoa` | Cadastro da pessoa nova |
| `sensor.cadastro_de_rosto` | Situação do cadastro |
| `sensor.reconhecimento_facial_pessoas_cadastradas` | Quantos IDs há na galeria; o atributo `cadastrados` traz nome, ID, amostras, foto e data de cada um |
| `camera.reconhecimento_facial_galeria_de_cadastrados` | Grade com a foto, o nome e o ID de cada cadastrado |
| `select.reconhecimento_facial_id_para_editar`, `text.reconhecimento_facial_novo_nome_do_id`, `button.reconhecimento_facial_renomear_id` | Troca o nome de um ID pelo HA (o ID continua o mesmo) |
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
  prioridade. Se alguém já cadastrado aparece no mesmo cômodo e a "pessoa nova" se parece com ele, era essa pessoa num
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
- **Luz:** o sensor *Luz na Sala* (um por cômodo) diz se a câmera vê luz normal, pouca luz ou
  infravermelho, e o histórico do HA guarda a hora de cada troca.
- **Melhor foto:** nota de 0 a 1000 que multiplica tamanho, nitidez, luz, contraste e estar
  de frente, ajustada pela pose da cabeça, pela qualidade do rosto (eDifFIQA) e por olhos
  abertos; não troca fotos logo depois de a luz mudar.
- **Só cadastra com foto:** um ID novo só é criado com foto **aceitável** (nota 120 ou mais) ou
  **boa** (400 ou mais). A foto é trocada sozinha quando aparece uma melhor.
- **Economia:** com o cômodo vazio, detecta 2 vezes por segundo; movimento ou rosto ativam o
  modo rápido (até 4 quadros por segundo) por alguns segundos. Quem já foi reconhecido só é
  conferido de novo a cada 2 s, e com todos reconhecidos e nada se mexendo a detecção cai
  para 1 vez por segundo.

### Instalação

1. Instale o App **go2rtc** (repositório `https://github.com/AlexxIT/hassio-addons`), adicione a
   câmera e crie os streams:

   ```yaml
   preload:
     sala: video
   streams:
     sala:
       - xiaomi://...            # ou rtsp://... da sua câmera
     sala_ia:
       - ffmpeg:sala#video=h264#width=1280#raw=-r 5#hardware
   ```

2. Na loja de Apps do Home Assistant, em **Repositórios**, adicione
   `https://github.com/JorgeFrancisco/Reconhecimento-Facial` e instale **Reconhecimento Facial**.
   Cada versão nova publicada aqui aparece como atualização no HA.

   Para trocar de instalação sem perder a galeria e as fotos: ligue a opção
   `export_gallery` (**Exportar galeria para o /share**) na instalação antiga e reinicie (copia tudo para
   `/share/reconhecimento_facial`). A instalação nova, ainda sem galeria, importa essa cópia
   sozinha ao iniciar. Depois de conferir, apague a pasta do `/share`.
3. Ajuste as opções e inicie: em **Câmeras**, um cômodo por linha (`room` e o endereço RTSP em
   `source`); os limiares podem ficar no padrão. É preciso ter o broker MQTT (Mosquitto) instalado.
4. Em Configurações > Dispositivos, ponha cada dispositivo "Reconhecimento Facial - <cômodo>" na
   área do cômodo.

A documentação das opções aparece na aba **Documentação** do App (`DOCS.md`).
