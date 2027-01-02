# Face Recognition for Home Assistant

[Português](README.pt-BR.md)

A Home Assistant App that tells you **who is in each room** of the house, using the cameras you already have. All processing is local,
and no video is recorded unless you ask for it.

> **Beta version.** Used every day in a single home, with two cameras and a mini PC. Reports from other devices are welcome in the
> [issues](https://github.com/JorgeFrancisco/Reconhecimento-Facial/issues). **Do not use it to open doors** (see [Security limits](#security-limits)).

![Now tab: one card per room, with the video and who is there](docs/now.png)

| Person details | History |
|---|---|
| ![Person details, with data, camera and tabs](docs/person.png) | ![History with text and numbers only](docs/history.png) |

The images come from a demonstration with fictional people and cameras.

## Requirements

- Home Assistant with the App store (Home Assistant OS or Supervised) on a **64-bit x86** machine, Intel or AMD. Raspberry Pi and other ARM
  devices are not supported.
- An MQTT broker, such as the Mosquitto App.
- At least one camera with an RTSP address. For cameras without RTSP, go2rtc can act as a bridge.
- About 3 GB of disk and 1 to 2 GB of free memory. A Celeron J4125 handles two cameras; the Intel graphics card is optional.
- The App page, the entities and the App log are available in **English and Portuguese**.

## Install on Home Assistant

1. In the App store, under **Repositories**, add `https://github.com/JorgeFrancisco/Reconhecimento-Facial`
   and install **Face Recognition**. It is about 2 GB, downloaded ready to use.
2. Start the App, open its page and accept the initial notice. The models are downloaded at that point. In the **Cameras** tab, add the first
   camera: the App tests the address before saving.
3. When someone appears, the **People** tab offers to enroll them. Afterwards, use **Collect samples** to improve recognition.
4. In your automations, use the sensor `sensor.who_is_in_<room>`.

More details in [Full installation](#installing-on-home-assistant) and in the **Documentation** tab of the App.

## Three ways to use it

A single engine, with the models from [uniface](https://github.com/yakhyo/uniface), is used in three ways:

| Form | What it is for |
|---|---|
| **Home Assistant App** | Tells HA **who is in each room** ("Ana", "Ana and Unknown", "Nobody"), with one gallery for all cameras and its own page for video, enrollment, history, cameras and settings |
| **[Standalone App](avulso/README.md)** | The same App and the same page, **without Home Assistant**, in an ordinary container: its own login, optional MQTT and a daily copy of the gallery |
| **Desktop program** (`app.py`) | The same processing in a window, to test and tune with a webcam, an RTSP camera or a video file. Its texts are in Portuguese only |

Models used:

| Model | Purpose |
|---|---|
| SCRFD (default) or RetinaFace | Detect faces |
| ArcFace MobileNet | Recognize |
| ArcFace ResNet-50 (optional, off by default) | Second, larger model, only for doubtful faces |
| MiniFASNet | Liveness check of the confirmed person |
| eDifFIQA, HeadPose and FaceAttribNet | Face quality, angle and state: photo and learning filter |
| FaceMesh | 478-point mesh |

## Privacy

- No video, capture or image history is recorded. The only exception is off by default: in the App, the **Record video** option of
  Collect samples keeps the video of each person's last sample collection for 1 hour.
- For each person, only the **embeddings** (numeric vectors of the face) and **one photo**, the best so far, are kept.
- The **history** of who was in each room has only text and numbers and is deleted after 30 days (adjustable).
- Recognition is entirely local: no image leaves your device. The internet is used to install and to download the models.
- The face gallery (`data/`, `*gallery*.json`, `galeria*.json`) **is not versioned** (see `.gitignore`).
- The desktop program records in `data/eventos.csv` the time, name and similarity of the main face (no images), separated by `;`.
  Use `--no-events` to turn it off, or delete the file to erase it.

## Your responsibility

- A face used to identify someone is **sensitive personal data** under laws such as the GDPR and the Brazilian LGPD. Tell the people who live or
  work there and ask for their consent, and do not enroll visitors without their knowledge.
- Outside the home, such as in a company or an apartment building, you need a legal basis and must respect the rights of the people being filmed.
- In HA, only administrators can open the App page, because it shows the cameras and can delete people. Supervisor 2026.10.4 or newer is required.

## Security limits

**Presence does not detect fake faces.** In a test with 513 public videos, the liveness check let 83% of the spoofing attempts through. A printed
photo or a screen (phone, tablet) in front of the camera can be recognized as the person, and the liveness check of the **confirmed person** can
also be fooled. So **do not use recognition alone to open a lock or a gate, or to disarm an alarm**: also require something a photo does not
have, such as a password, a key or a confirmation on the phone. It is meant for presence and comfort (lights, notifications, music), where a
mistake does not put the house at risk.

## Code structure

The code lives inside the App folder (`ha-app/reconhecimento_facial`), because HA builds the image only from what is in it. The code is in
English; comments are in Portuguese.

```
ha-app/reconhecimento_facial/
  facerec/               core: knows nothing about HA, MQTT or windows
    config.py, tuning.py   options, default values and the texts of the settings
    i18n.py, languages/    texts in other languages
    models.py, device.py   model loading and where they run: CPU, graphics card or NPU
    hub.py, together.py    brings the cameras together (shared gallery) and analyzes them in parallel
    room.py                videos of a room (one or two streams)
    engine.py              engine of one camera: takes frames, keeps tracks and presence
    tracking.py, pace.py   follows each face between frames and sets the detection pace
    detail_watch.py        with two streams, when to open the main one and when its reader is stuck
    presence.py            who is in the room
    confirm.py             confirmed person, with stricter rules
    liveness.py            liveness check: a real face, or a photo or screen
    second_opinion.py      second model, for doubtful faces
    enrollment.py          new person, enrollment offer and visitors
    guided.py, photo_swap.py   Collect samples and Change photo
    suspect_watch.py       samples that may belong to another person
    exclusion.py           exclusion zone (a small face there does not count)
    room_light.py          light of the room and the set each sample goes to
    history.py, records.py history database, with text and numbers only
    stats.py               daily summary for the statistics
    ptz.py                 turns the camera (ONVIF)
    gallery/               people, samples, photos and safe storage
    vision/                camera, motion, light and face quality
  adapters/
    homeassistant/       the App: page, MQTT, Supervisor and, standalone, login and gallery copy
    desktop/             desktop window and laboratory extras
  tests/                 tests (no camera and nobody's photos)
avulso/                  installation without Home Assistant
app.py                   opens the desktop program
```

To run the tests:

```powershell
cd ha-app\reconhecimento_facial
..\..\.venv\Scripts\python -m unittest discover -s tests -t .
```

## Tests

Besides the automated tests, which run on every change, these were run by hand on a Windows notebook and, for the full disk and the power cuts, in a Linux virtual machine. They are not exhaustive.

**Failures (January 2027).** The whole App was running, with a simulated camera and a test gallery.

| Failure | What was done | Result |
|---|---|---|
| Interruption | The process was killed 131 times, during use and during startup | None of the 887 confirmed changes was lost, and no deleted person came back |
| Power cut, simulated in a virtual machine | The virtual machine was switched off without warning, as if unplugged: 13 times during use, 9 in the middle of restoring a copy and 14 right after it | None of the 131 confirmed changes was lost. After a restore, the gallery was always whole: the previous one or the one from the copy |
| Write cut short | 120 cuts at random points of the history write log | The history always opened intact, without the last records |
| Damaged file | 24 cases: garbage, cut, empty, missing or with a damaged page | People and samples came back from the safety copy. The history has no copy: with one damaged page it lost about 40 records out of 6,000; with the file cut or its start destroyed, it began empty |
| Full disk | A real 24 MB disk, completely full and almost full: 126 changes with little space left, killing the App 21 times | No database was damaged, and nothing reported as saved was lost. The page warns when a change is not saved yet; the App tries again every minute, and the change is lost only if the App stops before there is space |
| Restoring a copy | Daily copy of the installation without HA, restored over another gallery and into an empty folder | Same people, samples and photos; a cut file is refused and nothing changes |
| Simultaneous changes | The whole App, with 3 clients on the page and 3 internal tasks changing the same gallery at the same time (enrolling, adding samples, renaming, deleting, joining a visitor to a person, suspending and restoring samples), killed 236 times | After about 42 thousand writes: every person with exactly the expected samples, none left without an owner, none with the wrong person |
| Interruption at each step | 16 gallery operations, stopped after each line of the code that writes to the disk: 229 different states of the disk, each one opened again | The gallery always had the state from before or after the change, never half of it |
| Updating from an older version | Galleries created with the code of 11 versions, from 1.4.8 to 1.15.1, opened by the current one and stopped after each line of the conversion: 388 states of the disk. From 1.4.8, 1.8.0 and 1.11.0, also stopped a second time during the recovery: 1370 states | Same people, names, samples, suspensions and photos in all of them |
| Restoring, stopped at each step | Copies made by 1.9.0, 1.15.1 and the current version, samples returned through `/share` and the import into a new installation: 477 states of the disk | Always the whole previous gallery or the whole one from the copy. The removed samples came back to the right people |

These tests found eight defects, fixed in 1.15.2, 1.15.3 and 1.15.4. The most serious: a power cut right after restoring a copy could erase the gallery. If `app.db` **and** its copy are damaged, the names, cameras and settings are lost, and the samples remain.

**Recognition (December 2026).** With 46,709 photos from a family collection, at the default threshold of 0.50: about 0.1% of comparisons between different
people were wrongly accepted, and 22.7% of the faces were not recognized, including those not detected. Small faces are the main cause. It is weak with babies up
to 2 years old. Your cameras and light will give different numbers.

**Large galleries (January 2027).** With 20 thousand people and 200 thousand samples, in part derived from public photos: about 20 ms to compare a face, 740 MB
of memory and 5 to 7 s to open the gallery.

**Home Assistant backup:** with the App running, 28 of 60 copies made while the gallery was being changed without pause had someone enrolled or changed at that moment without samples. Those who were not changing were always
whole. That is why, from 1.15.4, Home Assistant turns the App off during the backup and on again afterwards. Older backups may have this problem.

**Not tested:** a power cut on a real computer (some disks say they have written before they really have), restoring a Home Assistant backup, and other homes, cameras and networks.

**Another language:** copy `facerec/languages/en.json` to `<code>.json`, translate the values, and add the code to the choices of the **Language** option in
`facerec/tuning.py`.

---

## Home Assistant App

### Architecture

```
RTSP camera ─┬─ main (3 MP) ──────────────────────────► Face recognition App ─► MQTT ─► Home Assistant
             └─ substream ─► go2rtc (kitchen_sub) ─┬──►  detection on the substream,  (Mosquitto)  sensors and
                             only relays           └──►  recognition on the main stream            switches
```

- **Two streams:** the App finds and follows faces on the **substream** (light, always open) and recognizes them on the face crop of the **main**
  stream, which is open only when there is motion, a face or someone in the room. With a single stream, the same video does everything.
- **go2rtc** only relays the substream (no conversion), so the camera sends it once even if another program reads it. Cameras without RTSP
  (such as Xiaomi) can come in through go2rtc.
- The entities are created by **MQTT discovery**, with no manual configuration in HA.
- Several cameras (one per room) are analyzed by the same App, with a single gallery.
- **Intel graphics card:** the camera video is decoded on it, when there is one. The face models can also use it, with the **Use the graphics
  card** option (off by default). If it fails, the App goes back to the CPU.

### App page

It opens from the HA side menu, with the HA login.

| Tab | What it has |
|---|---|
| **Now** | Who is in each room, live video, light and buttons to turn the camera |
| **People** | New person, details of each person (Collect samples, Change photo, Rename, Samples and Delete), suspect samples and similar pairs |
| **History** | Who was in each room, sightings and light changes |
| **Statistics** | Sightings, time with someone in each room, how often each person is recognized and the App usage, for today, 7 or 30 days |
| **Cameras** | Add, test and edit cameras, the switches of each one and the exclusion zone |
| **Settings** | Language, thresholds, pace, models and how long the history is kept |

### Entities created in HA

Each camera becomes a device, which can be assigned to its area. The table shows the kitchen; an office gets `sensor.who_is_in_office`, and so on.
HA receives only what automations need: video, enrollment, gallery, history, cameras and settings stay on the App page.

The language of the entities is set once, when the initial notice is accepted: Portuguese if Home Assistant is in Portuguese, English otherwise.

| Entity | What it is |
|---|---|
| `sensor.who_is_in_kitchen` | Names of who is in the room ("Someone not identified" if it saw a face but could not name it, or "Nobody"); "Analysis error" or "No camera" when the App cannot see the room, with the reason in the `error` attribute |
| `sensor.confirmed_person_in_kitchen` | Who was recognized with stricter rules (facing the camera, several frames, liveness check); the attributes have the confidence (the lowest similarity, from 0 to 100), the time, the liveness check and the last confirmation |
| `switch.face_recognition_kitchen` | Turns recognition on and off in that room; when off, the video is closed |
| `switch.confirm_people_kitchen` | Turns the confirmed person on and off in that room (starts on) |
| `binary_sensor.invalid_exclusion_zone_kitchen` | On when the exclusion zone has not been valid for 2 minutes; goes back to normal with **Revalidate zone** on the App page, or when the App recognizes the place |
| `switch.face_recognition_all_cameras` | Turns all cameras on and off |
| `binary_sensor` "New person to enroll" | On when there is a new person to enroll |

### How it works

- **Tracking:** each face is followed between frames; recognition uses the **average** of the last frames of the same person, which cancels the
  noise of bad frames.
- **Margin between people:** it gives a name only when the similarity to that person is clearly higher than to anyone else; when in doubt, "Uncertain".
- **Learning:** when recognition is certain, the average of the last good frames is kept as a new sample of the person (at most every 15 s),
  improving with the angle and light of the camera. It learns only from large, frontal, sharp, uncovered faces without sunglasses.
- **Two people crossing:** a good face that appears in the place of another and does not resemble it becomes another track and does not inherit the name.
- **Safe gallery:** one database for names and settings (`app.db`) and another for the samples (`samples.db`), each with a copy beside it. A write
  goes in whole or not at all.
- **Second model when in doubt** (off by default): a larger model checks the faces in which the first one found someone similar but was not certain.
  It can confirm that name, never give another person's.
- **Samples by angle and light:** each person has separate sets for faces to the front, right and left, in normal light and in low light.
- **Suspect samples:** the App warns when a sample seems to belong to another person and, with strong evidence, suspends it without deleting it.
- **Exclusion zone:** marks a place in the image where a small face does not count, such as a screen that shows photos.
- **New person:** an unknown person followed for a few seconds starts collecting samples, and the enrollment offer appears. If nobody names them,
  they are kept as a "Visitor" and the offer comes back when they return.
- **Sightings:** each face that leaves the view becomes a line in the history, with who it was or why it was not recognized. Text only, no image.
- **Saving resources:** with an empty room, the App looks for faces less and less often, down to once every 5 s when everything is still; any change in
  the image makes it look at once. Motion or a face turns on the fast mode (up to 4 frames per second) for a few seconds.

### Installing on Home Assistant

To install without Home Assistant, see [standalone](avulso/README.md).

1. (Optional, with two streams) Install the **go2rtc** App (repository `https://github.com/AlexxIT/hassio-addons`) and create a stream that only
   relays the substream:

   ```yaml
   streams:
     kitchen_sub:
       - rtsp://user:password@IP:554/cam/realmonitor?channel=1&subtype=1
   ```

   In the App, the **light video** address (`detect_source`) points to `rtsp://172.30.32.1:8554/kitchen_sub` (go2rtc as seen from inside HA),
   and the **main** one (`source`) goes straight to the camera.

2. In the Home Assistant App store, under **Repositories**, add `https://github.com/JorgeFrancisco/Reconhecimento-Facial` and install
   **Face Recognition**. Each new version published here shows up as an update in HA.

   To move to another installation without losing the gallery and the photos, turn on `export_gallery` (**Export gallery to /share**) in the old
   one and restart it (it copies everything to `/share/reconhecimento_facial`). The new installation, still without a gallery, imports that copy when
   it starts. The old one deletes the copy after 24 hours, as long as it stays on; if you remove it before that, delete the `/share` folder yourself.
3. Install the MQTT broker (Mosquitto) too, if you do not have one. Start the App and add the cameras in the **Cameras** tab of its page.
   The App options in HA are only a shortcut for the first time: after that, cameras and settings are changed on the page.
4. In Settings > Devices, assign each "Face Recognition - <room>" device to its area.

The full documentation is in the **Documentation** tab of the App ([DOCS.md](ha-app/reconhecimento_facial/DOCS.md)). The release notes are in
[CHANGELOG.md](ha-app/reconhecimento_facial/CHANGELOG.md).

---

## Desktop program (`app.py`)

A window for testing and tuning, with the same engine as the App. Its texts and the log are in Portuguese, and its details are in the
[Portuguese README](README.pt-BR.md#1-programa-do-computador-apppy).

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
winget install Gyan.FFmpeg                                       # reader for network cameras (the same as the App)
.venv\Scripts\python app.py                                     # last camera chosen (or webcam 0)
.venv\Scripts\python app.py --source rtsp://IP:8554/kitchen_sub  # network camera by its address
.venv\Scripts\python app.py --source video.mp4                   # video file
```

Main keys: `v` video with a box and the name on each face, `1` main face enlarged, `2` face mesh, `c` choose the camera, `g` graphics card on or
off, `n` name a person, `q` quit. `app.py --help` lists the options.

---

## License

The code is available free of charge for **non-commercial use**, under the [PolyForm Noncommercial License 1.0.0](LICENSE). Personal use is allowed.
Commercial use needs a separate license, which can be requested through the [repository](https://github.com/JorgeFrancisco/Reconhecimento-Facial).

**The face models belong to third parties**, are not part of this project, and the main ones are released only for non-commercial research. See
the terms of each one in [THIRD_PARTY.md](THIRD_PARTY.md).
