# Face Recognition without Home Assistant

[Português](README.pt-BR.md)

The same App, with the same page, in an ordinary container. The differences are that the App has its own login and MQTT is optional. The page
follows the language of the browser (English or Portuguese); the log uses the language chosen when the initial notice is accepted.

## Install

You need a 64-bit x86 computer with Docker or Podman. In this folder:

```sh
docker compose up -d     # or: podman compose up -d
docker compose logs | grep "this code"
```

1. Open `http://localhost:8099`.
2. Create the password with the code shown in the log. Without the code, nobody can create the password in your place.
3. Accept the initial notice. The App downloads the models at that point.
4. In the **Cameras** tab, add the first camera.

## Security

- The page is open only to the computer itself. To use it on the network, replace `127.0.0.1:8099:8099` with `8099:8099` in `compose.yml`,
  preferably behind a proxy with HTTPS. Without HTTPS, the password and the images travel the network in the clear.
- Never expose the port directly to the internet.
- With a proxy, forward the `X-Forwarded-Proto` header. The wait after several wrong passwords then applies to everyone who comes in through it.
- **Forgotten password:** stop the App, run `docker compose run --rm reconhecimento python -m adapters.homeassistant.access` and start it
  again. The App shows a new code in the log, and the gallery is not affected.
- A face used to identify someone is sensitive personal data under laws such as the GDPR and the Brazilian LGPD. Outside the home, you need a legal
  basis, such as consent, and must inform the people who pass by the cameras.

## Gallery copy

Once a day, the App writes to `backup/` a file with the people, the samples and the photos, and keeps the last 7. Camera addresses and passwords,
the page password and the history are not included. Keep a copy on another disk.

**Anyone deleted from the App remains in the copies already made** until they expire. To erase them for good, delete those files too.

To restore a copy:

```sh
docker compose stop
docker compose run --rm reconhecimento python -m adapters.homeassistant.backup /backup/galeria-YYYY-MM-DD.zip
docker compose up -d
```

The previous gallery stays in the data folder, in an `antes-de-restaurar-*.zip` file ("before restoring"). Delete it after checking.

## What changes compared with HA

| Feature | In HA | Standalone |
|---|---|---|
| Login | The HA one | The App's own |
| Who is in each room | Page and entities | Page, and MQTT if configured |
| Camera motion sensor | Used, if set | Not used: the App detects motion from the image |
| Sample collection video | App page and the chosen folder | App page and the `videos` folder of the data |
| Backup | HA backup | `backup` folder |
