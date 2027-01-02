# Reconhecimento Facial sem o Home Assistant

[English](README.md)

O mesmo App, com a mesma página, em um contêiner comum. A diferença é que o login é do próprio App e o MQTT é opcional.

## Instalar

Precisa de um computador x86 de 64 bits com Docker ou Podman. Nesta pasta:

```sh
docker compose up -d     # ou: podman compose up -d
docker compose logs | grep código
```

1. Abra `http://localhost:8099`.
2. Crie a senha com o código que apareceu no log. Sem o código, ninguém cria a senha no seu lugar.
3. Aceite o aviso inicial. O App baixa os modelos nessa hora.
4. Na aba **Câmeras**, acrescente a primeira câmera.

## Segurança

- A página vem aberta só para o próprio computador. Para usá-la na rede, troque `127.0.0.1:8099:8099` por `8099:8099` no
  `compose.yml`, de preferência atrás de um proxy com HTTPS. Sem HTTPS, a senha e as imagens passam abertas pela rede.
- Nunca exponha a porta direto na internet.
- Com um proxy, repasse o cabeçalho `X-Forwarded-Proto`. A espera depois de várias senhas erradas passa a valer para todos
  que entram por ele.
- **Senha esquecida:** pare o App, rode `docker compose run --rm reconhecimento python -m adapters.homeassistant.access` e ligue de
  novo. O App mostra um código novo no log, e a galeria não é afetada.
- O rosto usado para identificar alguém é dado pessoal sensível (LGPD). Fora de casa, é preciso uma base legal, como o
  consentimento, e avisar quem passa pelas câmeras.

## Cópia da galeria

Uma vez por dia, o App grava em `backup/` um arquivo com as pessoas, as amostras e as fotos, e mantém os 7 últimos. Endereços
e senhas das câmeras, a senha da página e o histórico não entram. Guarde uma cópia em outro disco.

**Quem for apagado do App continua nas cópias já feitas** até elas vencerem. Para apagar de vez, apague também os arquivos.

Para voltar uma cópia:

```sh
docker compose stop
docker compose run --rm reconhecimento python -m adapters.homeassistant.backup /backup/galeria-AAAA-MM-DD.zip
docker compose up -d
```

A galeria anterior fica na pasta de dados, num arquivo `antes-de-restaurar-*.zip`. Apague-o depois de conferir.

## O que muda em relação ao HA

| Função | No HA | Avulso |
|---|---|---|
| Login | O do HA | O do App |
| Quem está em cada ambiente | Página e entidades | Página, e MQTT se configurado |
| Sensor de movimento da câmera | Usado, se informado | Não usado: o App percebe o movimento pela imagem |
| Vídeo do Juntar amostras | Página do App e a pasta escolhida | Página do App e a pasta `videos` dos dados |
| Cópia de segurança | Backup do HA | Pasta `backup` |
