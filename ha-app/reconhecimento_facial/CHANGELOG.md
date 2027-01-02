# Changelog

Notes in Portuguese, including versions before 1.12.0:
[CHANGELOG.pt-BR.md](https://github.com/JorgeFrancisco/Reconhecimento-Facial/blob/main/ha-app/reconhecimento_facial/CHANGELOG.pt-BR.md)

## 1.16.4

- **A lowered head no longer keeps the identity confirmed:** the up and down tolerance went from 25° to 15°, and, after a refused image, two good ones in a row
  are needed to renew the time. Before, a single image measured within the limit was enough.
- **More precise live face angle:** shown in steps of 1°, averaged over the last measurements, instead of steps of 5°.

## 1.16.3

- **Staying confirmed now requires facing the camera:** before, only confirming required it, so a tilted head kept the confirmation. Now the time only renews with an
  image that would also confirm: face straight (with some tolerance sideways and up or down), close enough, and with an approved liveness check.
- **Shorter times:** the confirmation ends after 10 s without such an image (it was 30 s), and 5 s after the person goes out of view (it was 10 s).
- **The card says why it is ending:** for example, "ends in 00:06: face turned or tilted".

## 1.16.2

- **Fewer false photo or screen suspicions:** a single bad liveness check no longer ends the confirmation. The App then checks every image, and ends it after three
  bad ones.
- **Faster status:** whoever faces the camera waiting for the confirmation is checked every 0.5 s, instead of every 2 s, and the Now tab is updated every second.
  The photo or screen warning gives place to the next reason after 3 s, instead of 10 s.
- **Clearer text:** the card says "Identity confirmed" or "Identity not confirmed".

## 1.16.1

- **Confirmation on the person's card:** in the Now tab, "Confirmed" or "Not confirmed", with the reason, now appears on the card of each person, next to "Out of
  view". Before, it was among the information of the room.
- **Countdown:** when the confirmation is not being renewed, the card shows how long it lasts and why, for example "Confirmed, ends in 00:08: out of
  view" or "no new liveness check" (face turned away or far).

## 1.16.0

- **Inconclusive liveness check:** a score that does not decide no longer ends the confirmation by itself. Two in a row do. A photo or screen still ends it
  at once, and an inconclusive check never confirms anyone.
- **Why someone is not confirmed:** in the Now tab, for example "Not confirmed: Ana (far from the camera)" or "(possible photo or screen)". Only with **Confirm
  people** on in that room.
- **Learning does not change:** a face with an inconclusive check is still not learned, in any camera.

## 1.15.5

- **Confirmed person:** the confirmation could last forever without another liveness check. If an image of the person, turned away, blurred, small or in
  infrared, took their place, they stayed confirmed. Now it ends after 30 s without another approved liveness check.
- **For automations:** someone who stays turned away from the camera leaves the confirmed person sensor after 30 s and comes back when facing the camera, so the
  sensor can change more often. The **Who is in** sensor does not change.

## 1.15.4

- **Original sample:** when it was suspended, and then the one that took its place was too, both were marked as the original. Now only the real one keeps the
  mark and goes back to the first place when restored. No sample was lost or went to another person.
- **Home Assistant backup:** Home Assistant now turns the App off during the backup and on again afterwards, so recognition stops for a moment. With the App
  running, someone enrolled or changed at that instant could be left without samples in the backup.

## 1.15.3

- **Power cut while restoring a copy (without Home Assistant):** if the power failed right after the restore, the gallery could be lost, along with the copy
  of the previous one. Now the previous gallery leaves only when the new one is on the disk. Found by cutting the power of a virtual machine.
- **Photos and daily copies:** they also wait for the disk before replacing the previous ones.

## 1.15.2

Fixes found in a round of failure tests (see "Tests" in the README):

- **Damaged history:** if only part of `history.db` was damaged, the App stopped recording history and showing messages. Now it sets the file aside and
  starts again with everything that can still be read.
- **Empty database file:** if `app.db` or `samples.db` became an empty file, the App started without people, although the safety copy was good. Now it uses the copy.
- **Renaming with a full disk:** the message now warns that the change is not saved yet, as it already did when deleting.
- **App started with a full disk:** the history comes back by itself when there is space. Before, it stayed off until the next restart.
- **Damaged sample database and a full disk at startup:** the App stops with a clear message and keeps the safety copy, which is used when there is space.
- **Restoring a copy (without Home Assistant):** an invalid file gives a clear message, and nothing is changed.

## 1.15.1

- **Texts left in Portuguese:** "Collect samples", the reasons a face was rejected (Statistics) and the name of an unnamed visitor now follow the chosen language.
- **Wording:** "1 sample" instead of "1 samples", and a clearer note about other visitors without a name.
- **Camera without an image:** the log now says that the camera answered but sent no image, instead of a technical line from ffmpeg.

## 1.15.0

- **App log in English:** the startup, warnings and errors come out in the same language as the entities in HA. Before the initial notice is accepted, the
  language of HA is used. Installations in Portuguese do not change.

## 1.14.1

- **New name:** the App is now called **Face Recognition** in the store, in the list of Apps and in the side menu. It is the same App: the gallery, the settings,
  the entities and the address of the repository do not change.
- **App without Home Assistant:** the log also shows in English the code to create the password, and the comments of `compose.yml` are in English.

## 1.14.0

- **Entities in English on new installations:** if Home Assistant is not in Portuguese, names, states and attributes are created in English, such as
  `sensor.who_is_in_kitchen`, "Nobody" and `people`. The language is set when the initial notice is accepted and does not change later, so that
  automations do not break.
- **No change for those who already use the App:** entities, states and attributes stay the same, in Portuguese.
- **App options in English:** the texts mention the tabs and buttons by their English names.
- **Documentation in English:** README, documentation and release notes. The Portuguese versions are beside them, in the `.pt-BR.md` files.

## 1.13.0

- **App page in English:** all the tabs, the initial notice and the login screen are available in Portuguese and in English.
- **Language in Settings:** Automatic, Português or English. With Automatic, the page follows the language of Home Assistant; outside it, of the browser.
- **Old records too:** what is already in the History appears in the chosen language, without changing what is stored.
- **No change in Home Assistant:** the names and states of the entities, the notifications and the log stay in Portuguese.

## 1.12.7

- **Leftovers of old formats deleted:** the files that earlier versions kept after moving the enrollment, the settings and the history to the databases are
  deleted at the first start. One of them still had the camera addresses, with the passwords. The App used none of them.
- **Future conversions:** the old file is deleted as soon as the database is checked. To go back to an earlier version, restore a backup of the App.
- **Names in English:** the models folder changes from `modelos` to `models`, without downloading anything again, and a damaged file is now kept with
  `.broken-` in its name, for 30 days.

## 1.12.6

- **Fast Statistics and History with many people:** with 20 thousand people and 10 thousand sightings a day, today's summary took 56 s and now takes 0.2 s.
  The History took 0.6 s and now opens at once. The numbers shown are the same.
- **30-day summary:** when someone is enrolled or renamed, only the days on which that person appeared are calculated again.
- **People tables in Statistics:** they show the first 50 and the total, in order.
- **Cleaning of expired records:** done little by little. Before, reducing Days kept could stop recognition for a few seconds.
- The history database gets an index at the first start, and versions up to 1.12.5 can no longer open it.

## 1.12.5

- **Repeated attributes removed from the Home Assistant sensors.** If one of your automations uses any of them, change it before updating:
  - In **Who is in**: `reconhecimento_ligado` (use the "Off" state or the switch), `camera_conectada` (use the "No camera" state) and `desconhecidos`
    (visitors already appear in the state).
  - In **Confirmed person**: `texto` (it is the state itself).

## 1.12.4

- **Faster comparison:** from the third frame of a face on, the App converted everyone's samples at each comparison. With 20 thousand people, that took
  0.56 s, and now takes 0.02 s. The recognition rules are the same.
- **Lighter loop in large galleries:** the names are gathered again only when the gallery changes.
- **First safety copy after opening:** done in the background, without stopping recognition.
- **Who is in sensor:** the attribute `pessoas_na_galeria`, with the names of everyone enrolled, was removed. The list is still in the People tab.

## 1.12.3

- **Faster start in large galleries:** the photos no longer go through the face detector at each start. With 20 thousand photos, that would take almost
  8 minutes. The App only checks, little by little and already in use, that each file is intact.
- **"Who is it?" tab:** shows the 60 people most similar to the visitor. The others appear through the search by name or ID.
- **Fewer pauses in large galleries:** saving a change, deleting someone, merging a visitor and updating the safety copy deal only with the people who changed.

## 1.12.2

- **Suspect check kept:** the result is stored in `suspects.db`. After a restart, the App checks only who changed and, if it stopped halfway, carries on from
  there. The file can be deleted: it is rebuilt, and is not part of the backup.
- The check always runs in the background, with pauses, whatever the size of the gallery.

## 1.12.1

- **Less memory in large galleries:** with 20 thousand people and 200 thousand samples, from 1.2 GB to 740 MB.
- People tab: with more than 60 people, the list appears in parts, with a "Show more" button and search by name or ID.
- Suspect samples: after the first check, only those who changed and those who may be affected are checked.
- Second model: only the people who changed are reviewed.
- Faster comparison in large galleries. The recognition and suspicion rules are the same.

## 1.12.0

- **Samples in their own database:** the numbers of the samples move from files to `samples.db`, separate from the App database. At the first start they are
  converted and checked one by one. The recognition rules are the same.
- **Faster opening of large galleries:** with 20 thousand people and 200 thousand samples, from 42 s to 6 s, and half the disk space.
- **Safety copy of the samples:** `samples.db.bak` receives only what changed. A damaged sample comes back from the copy by itself.
- **Recovering from a backup:** copy `samples.db` from the backup to `/share/reconhecimento_facial` with the name `juntar_amostras.db`.
- **Fixes:** if the App stopped right after someone was deleted, the copy of the database kept that person until the next change. A conversion interrupted by a
  full disk lost the samples of the second model.
- **To go back:** earlier versions cannot open the new format. Restore a backup of the App made before the update.
