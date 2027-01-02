# Face Recognition

[Documentação em português](https://github.com/JorgeFrancisco/Reconhecimento-Facial/blob/main/ha-app/reconhecimento_facial/DOCS.pt-BR.md)

Reads one or more RTSP cameras (directly or through go2rtc), recognizes faces with uniface and creates in Home Assistant, for each room, the
sensor **Who is in Kitchen** (`sensor.who_is_in_kitchen`), with states such as "Ana", "Ana and Unknown", "Unknown", "Someone not identified" (it saw
a face but could not tell whose) or "Nobody". The gallery of people and the enrollment are shared by all cameras.

Each room has its own sensors, with its name: a camera in the Office creates **Who is in Office** (`sensor.who_is_in_office`). In this text, the
Kitchen is only the example.

## What goes to Home Assistant

HA receives only what automations need. Video, enrollment, gallery, history, cameras and settings stay on the **App page**.

- In each room: **Who is in**, **Confirmed person**, **Invalid exclusion zone** and the switches **Recognition** and **Confirm people**.
- Shared: the switch **Face recognition (all cameras)** and the notice **New person to enroll**.

**Language of the entities.** It is set once, when the initial notice is accepted: Portuguese if Home Assistant is in Portuguese, English otherwise.
It does not change later, not even with **Settings > Language**, which applies only to the page: automations depend on the names, states and
attributes. Installations from before version 1.14.0 stay in Portuguese.

| In English | In Portuguese |
|---|---|
| `sensor.who_is_in_kitchen` | `sensor.quem_esta_no_ambiente_kitchen` |
| `sensor.confirmed_person_in_kitchen` | `sensor.pessoa_confirmada_no_ambiente_kitchen` |
| `binary_sensor.invalid_exclusion_zone_kitchen` | `binary_sensor.regiao_de_exclusao_invalida_kitchen` |
| `switch.face_recognition_kitchen` | `switch.reconhecimento_kitchen` |
| `switch.confirm_people_kitchen` | `switch.confirmar_pessoas_kitchen` |
| `switch.face_recognition_all_cameras` | `switch.reconhecimento_facial_geral` |
| "Nobody", "Unknown", "Someone not identified" | "Ninguém", "Desconhecido", "Alguém não identificado" |
| "No camera", "Off", "Analysis error" | "Sem câmera", "Desligado", "Erro na análise" |
| `people`, `unidentified`, `error` | `pessoas`, `nao_identificado`, `erro` |
| `confidence`, `last`, `name`, `liveness`, `when` | `confianca`, `ultima`, `nome`, `rosto_de_verdade`, `quando` |

**No video or capture is recorded**, unless you turn on **Record video** in Collect samples (off by default; see **Sample collection video**). Inside the
App, only the gallery of embeddings (numeric vectors of the faces) and **one photo per person** (the best so far) are kept. Each person has a folder
with their ID, `/data/people/<ID>`, with the photo in `photo.jpg`. Names, suspended samples, cameras and settings are in the database `/data/app.db`;
the numbers of the samples, and where each one came from, in `/data/samples.db`; the history, in `/data/history.db`.

Each sample is written once and never changes. The databases are written safely: a change goes in whole or not at all. Each one has a copy beside it
(`app.db.bak` and `samples.db.bak`), used if the main one is damaged. The damaged one is renamed and kept; the samples one is removed after 30 days, or
when someone is deleted. `suspects.db` keeps the result of the suspect check: it can be deleted and is rebuilt. If `app.db` and its copy are both lost,
people come back from the samples, and only the names and settings have to be entered again. If a sample is damaged, it comes back from the copy;
without a copy, only that sample leaves recognition. With a full disk, the App keeps working and tries to write again every minute.
The history has no copy: if it is damaged, it starts again with what can still be read.

The samples database also records which recognition model produced them. If the model is another one, the App stops and explains it in the log, without
changing anything: the samples of one model do not work with another.

The App log uses the same language as the entities.

## Security limits

**The presence sensor does not detect fake faces.** A printed photo or a screen (phone, tablet) in front of the camera can be recognized as the person,
and the **Who is in** sensor shows their name as usual.

The sensor **Confirmed person in Kitchen** is stricter: it requires a face to the front in several consecutive frames, a similarity of 0.60 or more and a
liveness check, which rejected photos and one video on a phone in our tests. In a test with 513 public videos, however, it let 83% of the attempts
through. The `confidence` attribute has the lowest similarity of those frames, from 0 to 100. It is not a percentage of certainty. Nobody is confirmed
in infrared. The confirmation ends 5 s after the person was last recognized, soon after a photo or screen takes their place (three bad
liveness checks; a single one only makes the App check every following image), or after 10 s without another image good enough to confirm (face turned or tilted, far from the camera or in infrared). The person is confirmed
again when facing the camera. In the Now tab, the person's card shows "Identity confirmed". When the confirmation is not
being renewed, it shows how long it lasts and why, such as "Identity confirmed, ends in 00:04: out of view" or "face turned or tilted". Whoever is not confirmed
appears with the reason, such as "Identity not confirmed: far from the camera". The switch **Confirm people in Kitchen** turns this off only in that room, at once.

**Do not use recognition alone to open a lock or a gate, or to disarm an alarm.** If it is part of such an automation, also require something a photo does
not have, such as a password, a key or a confirmation on the phone. Use it freely for presence and comfort: lights, notifications, music.

## Consent and access

- A face used to identify someone is sensitive personal data under laws such as the GDPR and the Brazilian LGPD. Tell the people at the place and ask
  for their consent.
- Only HA administrators can open the App page. Supervisor 2026.10.4 or newer is required, as it tells the App who opened the page.
- The face models belong to third parties, and the main ones are released only for non-commercial research: see
  [THIRD_PARTY.md](https://github.com/JorgeFrancisco/Reconhecimento-Facial/blob/main/THIRD_PARTY.md).

## Several cameras

Add the cameras in the **Cameras** tab of the App page. What counts is what is in its **Cameras** and **Settings** tabs.

If you prefer, fill in the App options in HA before starting it for the first time. After that, changing those options has no effect. In the **Cameras**
option, put one entry per room:

```yaml
- room: Kitchen
  source: rtsp://172.30.32.1:8554/kitchen
- room: Office
  source: rtsp://172.30.32.1:8554/office
```

- `room`: name of the room; `source`: RTSP address, of the camera itself (`rtsp://user:password@IP:554/...`; special characters of the password with `%`,
  e.g. `@` = `%40`, `#` = `%23`) or of a go2rtc stream (for cameras without RTSP, such as Xiaomi).
- `detect_source` (optional): the **substream** of the same camera (on many cameras, the same address with `subtype=1`; preferably 640x360, in the
  proportion of the main one: a substream squeezed to 640x480 is stretched back). For the camera to send the substream only once, to the App and to the
  video on the page, use a go2rtc stream that only relays it (`rtsp://172.30.32.1:8554/<name>`). With it, the App finds and follows the faces on the
  substream, which is light and arrives without delay, and uses `source` (main) only to recognize: it takes the face box to the main stream, finds the
  face again only in a crop around it and recognizes it with the full detail. If the main stream falls behind (camera network), the face waits for the
  next image in sync. If the crop of the main stream goes 30 s without finding the face that the substream clearly sees, the App reopens the main one.

  The main stream is **open only when needed**: it opens with motion (camera sensor or the App's own detector), with a face in view, with someone in the
  room or during enrollment and Collect samples, and closes after 2 minutes without any of that. The substream is always open.

  ```yaml
  - room: Office
    source: rtsp://user:password@IP:554/cam/realmonitor?channel=1&subtype=0
    detect_source: rtsp://user:password@IP:554/cam/realmonitor?channel=1&subtype=1
  ```
- `motion_entity` (optional): the camera's own motion sensor in HA. When it turns on, the search for faces speeds up at once.
- The App reads RTSP with ffmpeg, decoding on the server's **graphics card** (Intel, VAAPI): it reduces the image to at most 1920 pixels wide and keeps only
  the frames it analyzes (one more per second than the `fps` option), discarding the others without holding any back. If the graphics card fails, ffmpeg
  uses the CPU (with a warning in the log). The password never appears in the log.
- The name of the room becomes the identifier of the entities in HA: without accents, in lower case and with `_` in place of spaces and punctuation
  ("Room 1" and "Room-1" both become `room_1`). A room whose identifier would clash with another's, or whose name has no Latin letters or numbers, is
  **ignored**, with the reason in the App log; the others work normally.
- Each room becomes a **device** in HA ("Face Recognition - Office"). In Settings > Devices, assign each one to its area.
- On the App page, two buttons per camera change the list of who is in the room: **Face mesh in the list** (live face and mesh of whoever is in view) and
  **Enrollment photo in the list**. One does not change the other, and the photo choice is kept between restarts.
- **Mark faces on the video** (off when the App starts) draws a box on the page over each face the detector finds. In the **Now** tab and in the person
  details, the face icon above the image does the same.
- **Zoom in full screen:** in the **Now** tab, open **Full screen** and zoom with two fingers. One finger drags the image, and a double tap zooms in or
  back to normal.
- The **gallery and the enrollment are shared**: whoever is enrolled on one camera is recognized on all of them, and a new person can be enrolled from any
  room, in the **People** tab.
- Each extra camera uses more CPU: with people in two rooms at the same time, each one is analyzed fewer times per second.

## When the analysis fails

The sensor **Who is in Kitchen** also tells you when the App cannot see the room, so that an automation does not take it for an empty room:

- **No camera**: the video is down. With two streams, also when the main one has not sent any image yet or has been open for 15 s without sending one. The
  time without images does not count as absence: when it comes back, whoever was in the room reappears and leaves only after the presence time that
  was left, if not seen.
- **Analysis error**: the video arrives, but the analysis has been failing for 3 s or more. The `error` attribute has the reason, and the App page shows the
  same warning. The other rooms carry on, and the App log has the full error.

An isolated failure changes nothing. When the analysis comes back, so does the normal state. In an automation that turns off the lights, wait for the state
"Nobody" instead of "any state that is not a name".

## Sightings (detailed history)

The sensor **Who is in Kitchen** only shows the name of whoever was recognized and the new person. Someone who passes without being recognized (face turned,
far away, resembling someone but not for certain) appears as "Someone not identified", if there is nobody with a name in the room. To tell the whole story,
every time a face leaves the view, the **History** tab of the App page receives a line, such as:

- Ana, similarity: Ana 0.71, Bia 0.03
- Unknown: resembles Bia, not similar enough to give the name
- Unknown: small, blurred or turned face in 12 of 14 frames

Each sighting also has the duration, the largest face size in px, the angle and the light. Text and numbers only: no image. A photo in a frame or on a
screen does not count as a person; it takes a few seconds to be ignored, and a face already recognized by name is not affected by this rule.

## App page

Open it in **Settings > Apps > Face Recognition > Open web UI**. The login is the Home Assistant one.

- **Now:** the new person or the visitor waiting for a name, with a button to say who it is, and who is in each room, with the ID, the color of each person
  and whether they are in view now or how long until they leave the room, the light and the camera status, updated every 3 seconds. It also shows the live
  image and, if the camera turns (ONVIF, with the user and password in `source`), the direction buttons and the movement step.
- **People:** the gallery (with more than 60 people, in parts and with search by name or ID), the new person to enroll, the suspect and suspended samples and
  the similar pairs. Tap a person to open the details: rename, delete, Collect samples, Change photo and the source of each sample.
- **History:** who was in each room, the sightings and the light changes of the last 30 days, with text and numbers only.
- **Statistics:** the numbers for today, 7 or 30 days, for all rooms or only one. **Summary** has the sightings, the faces detected and who was seen last;
  **Rooms** compares the time with someone, the busiest time and the light; **Recognition** shows how often each person is recognized and why a face was left
  without a name; **Usage** shows the CPU, the memory, the graphics card and each model. The percentage of each person is an estimate: an unnamed
  sighting counts for the most similar person.
- **Cameras:** add, test, edit and remove cameras, the general switch, the buttons of each camera and the exclusion zone. **Recognize faces**, **Confirm
  people** and the general one are also Home Assistant switches: a change in one place changes the other. The button **Use the camera motion sensor** appears
  only for cameras with the `motion_entity` option.
- **Settings:** the limits of recognition, learning, pace and processing, with the default value of each one, and the **Language** of the page. With
  **Automatic**, the page follows the language of Home Assistant or, outside it, of the browser.

## Exclusion zone

A screen that shows photos, or a picture with someone's face, can appear as "Unknown". To make the App ignore that place, open its page, go to **Cameras**
and press **Open** in Exclusion zone, mark the squares over the screen and press **Save zone**. On the phone, use two fingers or **+** to zoom in and **Move
image** to reach the right place. **Undo** reverts one mark at a time, including **Clear all**, and **Back to the saved zone** discards what has not been saved.

- Only a **small** face (up to 4% of the image width, 77 px in 1920) that is almost entirely inside the zone is ignored. Someone passing in front has a
  larger face and is still recognized. Someone far away, right behind the zone, may be ignored: mark only the screen, without much slack.
- The ignored face does not count as a person, does not appear in the sightings, does not speed up the search and does not open an enrollment offer.
- **If the camera turns**, the zone stops being valid within seconds, so as not to hide another place, and becomes valid again when the camera returns to the
  same view. A change of light, an open door or a moved chair does not count as a turn. With the image very dark or almost fully covered for more than 30 s,
  the App cannot check, and the zone also stops being valid until it can.
- **Revalidate zone:** with the zone invalid, the page shows the saved squares in amber (in red, it is valid) and a warning. If they are over the right place,
  press **Revalidate zone**: the App starts using the current image as the reference. If not, mark a new zone.
- **See the zone on the video:** in the **Now** tab and in the person details, the striped frame icon shows or hides the zone over the image. It works the
  same way whether shown or not.
- The sensor **Invalid exclusion zone** of each room turns on after 2 minutes in a row in that situation and can be used, for example, by an automation that
  notifies your phone.
- The image goes from memory to the page and is not recorded. What is kept are the squares and numeric points of up to 6 views of the place, in different
  light, used to detect a turn.

## Enrolling a new person

When someone the App does not know comes in, it starts collecting samples of the face (in memory only) and the room shows "Unknown". With 8 samples of the
same face (they do not have to be consecutive), it turns on the sensor **New person to enroll**, and the **People** tab of the App page shows the face, the
name field and the enroll button.

Someone who passes without stopping counts too: good images from different sightings of the same person, in the same room and within 5 minutes, are added up.

- **Poor photo** (a person always seen from afar or in the dark): the offer appears anyway, with the best photo there is and a warning to check who it is. If
  they resemble someone enrolled, the status says so. The photo is replaced automatically when an acceptable one appears.
- **Suggested name:** if the new person resembles someone enrolled, the name field already has that name; if it is not them, change it before enrolling.
- **Enrollment refused:** the reason stays in the **People** tab for 1 minute; the offer stays open.
- **Only good samples are enrolled:** the same minimum quality as learning (**Minimum quality to learn**, 0.35). A small or dark face gives a noisy sample, and
  an enrollment made only of those would attract bad frames of other people. With fewer than 8 good ones, the enrollment is refused.
- The offer **has no deadline**: it stays until **another person** appears after the new person has left the view. If **another** unknown person comes in, the
  enrollment moves to them.
- If someone already enrolled appears in the same room and the "new person" resembles them, it was that person in a bad frame: the offer is cancelled.
- If the name entered already exists, the samples are added to that person.
- An **acceptable** photo scores 120 or more, a **good** one 400 or more; below that, it is poor. The photo is replaced automatically by a better one (at least
  15% higher). It is only used to show who it is; recognition uses the samples, not the photo.
- If nobody gives a name by the end of the offer, the person is kept as a **Visitor**. When they return, the offer appears again; you can also name them
  later, **without them being present**, in the visitor's details, tab **Who is it?**.

### Completing a weak enrollment

An enrollment with few samples (fewer than 3, for example made with another camera) may not recognize the person on this camera. In that case, the App collects
samples of them as a new person, and the offer says whom they resemble. Enter that name and the samples go to the existing ID. An enrollment that is already
complete only receives samples from a new person with an acceptable photo, so that you can check it is the same person.

### Guided enrollment (Collect samples)

When the person only passes by sideways and the offer does not appear, you can collect samples on request: in the **People** tab, open their details, choose
the camera, above the video, and the time, and press **Collect samples**. During that time (30 seconds by default), the App keeps in that ID the good faces
(sharp, facing the camera or turned up to about 60 degrees). Ask the person to be **alone** in front of the camera, start by looking at it and then turn the
head slowly to both sides. The progress and the result appear in the details.

So as not to keep someone else's face: only frames with a single face count, the first good face defines the person, a face recognized as another enrolled
person is ignored and, at the end, samples that stand out from the average are discarded. With fewer than 4 good faces, nothing is kept.

Someone with 15 or more samples in that light does not receive faces with a quality below 0.10. Someone with fewer accepts any score: a weak sample is better
than none. The result shows, for each light, how many samples were accepted, how many replaced worse or repeated ones and how many were refused, and why.

#### Sample collection video

With **Record video** turned on in the person details (off by default), the **Collect samples** button also records the main stream of the chosen camera, in
the original quality and without audio, while the collection is active. It is useful to check what the camera saw when the samples turn out poor.

- **Watch video**, in the person details, opens the video in the browser player. If it does not accept the camera format, the page offers to download the file.
- The video stays **in the App only**: only the last one of each person. In **Settings > Video folder** you can choose **Media** or the **Share folder**.
- It is deleted 1 hour after it ends. With the App stopped nobody deletes it: an expired one goes when the App opens again.
- **Delete video** deletes that person's video at once. The samples stay.
- **Stop and save** ends the video there; **Cancel and discard** and deleting the person erase it at once.
- In the App only, it is seen only through the page, by administrators, and is not part of the backup. In Media or share, whoever has access to those HA folders
  also sees it, and an HA backup that includes them, made at that time, takes the video along.

### Suspect and suspended samples

The App checks whether any sample of an enrollment belongs to another person (for example, because of a mistyped name). Depending on the evidence, it warns or
suspends. **Nothing is deleted.**

**Suspect samples** stay in use. Each alert has the person and the ID, the type, whom it resembles, the evidence with the numbers, why it was not suspended and
since when.

- **looks like another person**: it is closer to another enrolled person, with at least three pieces of evidence.
- **does not match the enrollment**: it hardly resembles the others. It is a weak sign: a turned or blurred face, or very different light, can also cause it. It
  is never suspended.
- **was added without matching the enrollment**: an enrollment with an existing name, a visitor merged into someone or a sample collection brought samples
  different from those already there.

**Suspended samples** leave recognition and learning. It happens only for "looks like another person", with all the strong evidence at once. The App does not
suspend, only warns, when:

- one of the two enrollments has fewer than 5 samples without suspicion, or the other person is an unnamed visitor;
- it would be more than a third of the enrollment (the wrong side may be the other one);
- the two enrollments are too similar: it may be the same person under two names. **That includes very similar relatives**, such as siblings, until you confirm
  that they are different people (see below).

To restore them, open the **People** tab and restore one, or all of a person, in the list of suspended samples. The option **Suspend samples of another person**
turns suspension off and keeps the warnings.

**Similar relatives.** The **People** tab shows the pairs of enrollments held by that last rule. If the two are different people, press **They are different
people** on the pair. Do not confirm if it is the same person under two names, because right samples could be suspended. **Undo confirmation** goes back, but does
not restore what has already been suspended.

Limits: if the wrong samples are the majority of a small enrollment, the App may take them for the right ones. Someone who is not enrolled is not recognized as
"another person": it only produces the weak warning. There is no image of each sample, because the App does not keep one.

### Where each sample came from

Each sample keeps the camera, the date, how it was added (enrollment, visitor, sample collection or learning), the face size, the angle, the brightness and the
quality. No image is kept. The details of each person, in the **People** tab, show how many came from each room, how many there are for each angle and light, and
the data of each sample. The angle and the quality decide which sample leaves when a set is full.

## Managing enrolled people

Everything is done in the **People** tab of the App page. Tap a person to open the details. They have the tabs **Collect samples**, **Change photo**, **Rename**,
**Samples** and **Delete**:

- **Rename:** another person's name cannot be used.
- **Change photo** (e.g. a hand in front of the face): choose the camera above the video and the time (120 s by default, from 10 to 600). During that time, the
  first acceptable photo of the person (facing the camera, sharp and well lit) replaces the current one, and a better one replaces it until the end. **Stop** ends
  it early. **Cancel and restore photo** brings back the previous photo.
- **Delete:** someone with a name is deleted only after that name is typed. The samples, the photo and the safety copy go; this cannot be undone.
- **Who is it?** (only in a visitor's details, in place of Rename): choose the person from the gallery or **Another person, not enrolled yet**. The list has the 60
  most similar; with more people enrolled, search for the others by name or ID.
  - For someone in the gallery, the App first shows what would change: samples that come in, that leave and that would be suspended, the enrollment today and
    after, and whether the photo would change. It also says whether it recommends merging.
  - **Merge with** (the name of the person) moves the samples, and the photo if it is better than the current one.
  - **Do not merge and delete the visitor** does not change the enrollment.
- You can also delete through the **Delete IDs** option (one per line), restarting the App.

## Learning

When it recognizes someone with certainty, the App keeps a new sample of the person from time to time (at most every 15 s), to improve with the angle and the light
of the camera. It learns only from **good** faces: large, facing the camera, sharp (eDifFIQA quality of 0.35 or more, option **Minimum quality to learn**), with no
mask or hand covering them and no sunglasses. A photo or a screen in front of the camera is not learned either (liveness check; not in infrared). The face must
also resemble the enrollment enough (option **Learning threshold**, 0.6) and not be nearly identical to an existing sample (0.85 or more), unless it can take its
place.

## Second model when in doubt

With the option **Second model when in doubt** (off by default), the App also uses a larger recognition model, which does better with dark, blurred or small faces
but is much slower. That is why it does not look at every face:

- The usual model keeps doing all the readings. If it is certain, nothing changes.
- If it finds someone similar, but up to 0.10 below the **Recognition threshold**, the larger one checks the best faces of that sighting, two at most, and can
  **confirm** the name about 1 second later. It never gives another person's name.
- The cameras do not wait for it. In infrared, or in front of a photo or a screen, it is not used.
- The name it gives counts for presence and sightings, but does not teach the gallery or count as a confirmed person.

The larger one needs its own samples, made from the image. The App does not keep the images of the samples, so **the old ones do not work**: after turning the
option on, use **Collect samples** with each person. What the App learns by itself also counts. It only helps those with 10 or more.

The first time, it downloads 174 MB. While the option is on, the App uses more memory and, for about 1 second at each check or new sample, more CPU.

## Graphics card

With the option **Use the graphics card** (off by default), the models that detect and recognize faces, and the second model, run on the Intel graphics card. The
CPU is freer, and the second model responds much faster: on a Celeron J4125, about 0.15 s per face instead of 1 s.

- If the card fails, the model goes back to the CPU by itself, with the reason in the log.
- **Check the answers from the card** (off by default): at startup, and then every 500 answers of each model, the card's answer is compared with the CPU's. If they
  differ too much, the model also goes back to the CPU. When off, the App trusts the card: a wrong answer without an error, as some old Intel cards with outdated
  software give, would go unnoticed.
- **Keep spare models in memory** (off by default): the CPU models are ready to take over at once. With the second model on, it uses about 400 MB more.
- If the driver brings the App down during the startup test, it starts again without the card. To test again, turn the option off and on.
- Face quality, angle, liveness check and face mesh stay on the CPU.

## Two people crossing

Each face is followed between frames and keeps its name for a few seconds in bad frames. If a **good** face appears in the place of another and does not resemble it,
it is treated as another person and does not inherit the name.

## Updating from old versions

The options and the gallery are converted automatically, keeping the configured values. What is in an older format is moved to the databases, read back, checked and
only then deleted. Older versions cannot open the new format: to go back, restore a backup of the App made before the update.

The news of each version appears in the HA update notice (`CHANGELOG.md`).

## Samples in normal light and in low light

Each person has two drawers of samples: **normal light** and **low light** (dark image, or a camera in infrared, when the image has no color). To recognition, the
same person in the dark is almost another person, so the App keeps each sample in the drawer of the light in which it was seen and compares the face with both.

Each drawer has three sets, with up to 45 samples each: **facing the camera** (up to 20° to each side), **turned left** and **turned right** (of the image). While
there is room, every good face goes in. With the set full, of the two most similar samples the one with the worse quality leaves, so a bad one does not take the
place of a good one. The original enrollment sample never leaves.

Someone who is not recognized in the dark improves with **Collect samples** done in low light: the samples go to the low light drawer and do not erase the normal
light ones.

The **Now** tab shows the light each camera sees: **Normal light**, **Low light** (color image, but dark) or **Infrared on** (image without color). It changes only
after 10 s in the same light.

### Recovering samples from a backup

Home Assistant turns the App off during the backup and on again afterwards: recognition stops for a moment, and the files are copied in step.

To bring back lost samples, take the `samples.db` file from a backup of the App and copy it to `/share/reconhecimento_facial` with the name `juntar_amostras.db`. From
a backup of versions 1.8.0 to 1.11.0, copy the people folder (`people`) with the name `juntar_amostras`. From a copy with all the people, or a backup up to 1.7.1, copy
`gallery.json` with the name `juntar_amostras.json`. The next time the App starts, the samples of each ID that still exists come back, and what was copied gets the
ending `.juntado`. IDs that no longer exist are ignored.

## Resource usage

With someone in the room, the App looks for faces in every frame (option **Frames per second**, 4 by default). With an empty room, it looks once per second (option
**Interval with an empty room**), or at once if there is a large change in the image.

With someone already recognized for certain, the App saves in two ways:

- That person's face is recognized again only every 2 s; in between, the App only follows its position. A new face, or another face passing in front, is recognized
  at once.
- If everyone in the image has been recognized and nothing has moved for 2 s, detection drops to once per second. Any movement brings the normal pace back at once.

The **Statistics** tab shows how many times each model ran, how long it took and the CPU usage.

### Records in the database

The App log has only the startup, the warnings and the errors. The records are in database tables (`history.db`), for the period in **Days kept** and with text and
numbers only. Each row has the time (`at`, in seconds since 1970) and the room (`room`). The texts are stored in Portuguese, and the page shows them in its language.

| Table | What it keeps |
|---|---|
| `minutes` | The summary of each minute of a room: searches, faces, times, light and learning |
| `cpu` and `delays` | CPU usage by part of the App and by video, and the delay of each video, every minute |
| `people` | The ID and the name of each enrolled person. Does not expire |
| `passages`, `passage_people` and `readings` | Each sighting, the similarity to each person and each reading of the face |
| `ignored` | Ignored faces, objects mistaken for a face and faces in the exclusion zone |
| `second_model`, `lights` and `refusals` | Names given by the second model, light changes and refused confirmations |
| `starts` and `saves` | Each start of the App, with the version and the time to open the gallery, and the time of each save. The starts do not expire |
| `messages` | Everything else, in words |

To query them, the page answers at `api/records?table=passages&room=kitchen&limit=100`, with the same access as the page (`start` and `end` limit the period).

The records are linked to the person by ID: when someone is renamed, the statistics keep adding up under the same person. When an ID is deleted, the old records keep
only the name of the time.

### Turning recognition off

- **Recognition in Kitchen** (one switch per room, in the device of the room): when off, the App closes the video of that camera, whoever was there leaves at once and
  the **Who is in** sensor shows "Off".
- **Face recognition (all cameras)** (in the "Enrollment and gallery" device): when off, no camera is processed, whatever the switch of each room says. When turned back
  on, each room returns to what its own switch says.
- The switches stay as they were left even after the App restarts.
