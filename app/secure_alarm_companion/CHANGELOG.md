# Changelog

## 0.14.0

- **Unlocking from inside can disarm the Guard.** Under *Settings*, *Locks*, turn on *Disarm when unlocked from inside* and choose the days and times; it starts as every day, 07:00 to 11:00. It is meant to disarm only a Guard armed Home; the app's documentation names the rare exceptions. A key can count too. Unlocking from Home Assistant still never disarms. **Know the risk:** during those times, anyone who can reach the knob, even through a broken pane, can switch the alarm off, if the app knows of no alarm running yet. The app then keeps trying for up to 15 minutes, so it can also switch off an alarm or panic that starts later.
- It is off at first, also after this update. Your settings for unlocking with a code stay as they are. **It has not been tried on a real lock yet.**
- The app now also reads Home Assistant's time zone with its administrator access.

## 0.13.0

- **Tags:** *Settings*, *Tags* lists them. Each belongs to a person with a PIN. You can rename a Tag, give it to somebody else, disable it and remove it. The Guard gets each change within seconds, also while it is armed, as with PINs.
- Add a Tag with the iOS app, which reads it over NFC. The app's page cannot. This needs integration 0.6.0. **A Tag that was added this way has not been tried on a real Guard yet.**
- A Tag works at the same times as its person's PIN. It stops when the PIN is turned off or outside its times, and is removed with the PIN.

## 0.12.0

- **Add a Detect:** *Settings*, *Detects*, *Add a Detect*. You need the 6-character Entry Key on its back. The page shows how far the pairing is, and what to do if it fails. The iOS app can do it too. **This has not been tried with a real Detect yet.** If it fails, please send the Guard's logs from *Support*.
- Each Detect has its settings under *Settings*, *Detects*: its name, room and placement, whether it sets off the alarm in *Home* and in *Away*, its chime, *Quiet open*, motion detection and its night light. Only the settings that have an effect at its placement are shown.
- A Detect can be removed there. The alarm must be off for that, and for adding one.
- Not there yet: the open and close test. A door or window Detect that keeps saying *Open* after pairing needs it.
- A new Detect no longer gets the room *Entryway* by itself. In Home Assistant this needs integration 0.5.0.

## 0.11.1

- Clearer texts under *Settings*: *Alarm options* explains *Quiet open* and *Reduced motion sensitivity*, and *Locks* shows each lock's area below its name.
- *Locks* no longer shows the last unlock. It says something only while it is not listening for unlocks, or while a disarm is still under way.
- *Send the settings again* under *Support* is now called *Force config update*.

## 0.11.0

- **The app's page is now an app of its own.** It opens on the alarm: what the Guard is doing, its sensors, and buttons for *Off*, *Home* and *Away*. *People and PINs*, *Rooms*, *Alarm options* and *Locks* each have a screen under *Settings*, as in the iOS app.
- **Setup is one step at a time.** A step that is done disappears, and the next one is shown.
- The colours and symbols follow the Guard: a light ring that is blue when armed, green while arming, yellow when it is time to disarm and red in an alarm. During a countdown the ring runs down.
- *Alarm options* are saved as soon as you change them.
- *Settings on the Guard* is gone. If a change does not reach the Guard, the screen it belongs to says so and lets you try again. *Send the settings again* is under *Support*.
- The devices are called *Guard* and *Detect*, without the maker's name.
- The page has a dark mode, and works at the width of a phone.

## 0.10.0

- **The Guard's room is now its area in Home Assistant,** and the same goes for each Detect. Set it on the device's page in Home Assistant, on the app's page under *Rooms*, or in the iOS app: it is the same setting everywhere. This needs integration 0.4.0. *The Guard's room* is gone from *Guard options*.
- The Guard and the Detects can only say certain room names. An area with a similar name gets the one that fits: *Entry* is spoken as "Entryway" and *Ensuite* as "Bathroom". To choose it yourself, add one of those names, such as *Den*, to the area's aliases in Home Assistant. An area with no fitting name, such as *Laundry*, is sent as text and is not spoken. That last part is not yet tested with a real Guard.
- If you had already chosen the Guard's room, it becomes the Guard's area once, if there is an area of that name and the Guard has none yet.
- Fixed: a room name with letters such as "é" or with a quotation mark would have reached a Detect garbled.
- Fixed: the page showed version 0.8.0 since that version.

## 0.9.1

- Fixed: the Guard's history named "Owner" for anyone it did not know, such as a person who has been removed. It now says "Unknown user". Entries from before this update keep the name they have.

## 0.9.0

- **Changes who can disarm from Home Assistant.** After this update and integration 0.3.0, only administrators can disarm from a dashboard, a script or the phone, until you allow others under *People*. For each person with a login, choose *No*, *With a PIN* or *Yes*. PINs at the Guard's keypad, lock links and automations work as before.
- New on the page: *People*. Give Home Assistant's users, and people without a login, a PIN for the Guard's keypad, with a schedule if you like. You can also view a PIN to share it; the page shows when that was last done. This needs integration 0.3.0.
- **Home Assistant now decides who exists.** Deleting a user there also removes the PIN they were given here, and deactivating them turns it off. Renaming them renames them on the Guard.
- After this update the Guard's owner is connected to Home Assistant's owner account and takes its name. The PIN stays the same. Other users the Guard already has keep working and are listed as "not in Home Assistant" until you connect or remove them.

## 0.8.0

- Fixed: a user name with a `]` in it kept every user's PIN except the first from reaching the Guard, and one with a `}` that user's own, while the page said that the PINs work. If you have such a name, press *Send everything again* on the page after this update.
- Prepares for pairing Detects: each Detect gets its settings whenever it connects, and the page shows for each one whether it has them. This is not yet tested with a real Detect. Pairing itself is not possible yet.

## 0.7.0

- New on the page: the Guard's options, such as the arming countdown, entry delays and what sets off the alarm. They reach the Guard by themselves.
- Enrolment and *Finish setup* now continue and keep their result when you close the page. If the app restarts in the middle, the page says so.
- If a second browser starts something that is already running, it follows the first one and says that its own entries were not used. If two people change options at the same time, the second is told instead of overwriting the first.
- Inside: the page and Home Assistant now use the same commands. This prepares for the iOS app.

## 0.6.0

- Changes to users, PINs and settings now reach the Guard by themselves. You no longer need to press *Finish setup* again, and a removed user's PIN stops working once the Guard confirms it.
- PIN changes are also sent while the alarm is armed. Other settings wait until it is off.
- The page shows, for each user and setting, whether the Guard has it, and why not if it does not.
- After this update the app sends everything to the Guard once. That starts when the alarm is off, and live data can drop for a few minutes.

## 0.5.3

- The app now follows the Guard's address. If your router gives the Guard a new address, the app picks it up the next time the Guard connects. You no longer need to reserve the Guard's address in your router.
- The app page shows the Guard's current address and where it came from.

## 0.5.2

- Fixed: with the Guard unplugged, Home Assistant kept showing mains power as
  on, and the backup battery level became unknown. The app misread two of the
  Guard's power reports. This is not yet tested on a real Guard.
- The app log now shows the Guard's raw power fields when they change
  (`[sac-api] guard power`).
- Update the integration to 0.1.5 too, so that its Problem sensor turns on
  when mains power is lost.

## 0.5.1

- New: when a lock disarms the Guard, the Guard's activity in Home Assistant
  says which lock it was, and the code slot if the lock reported it. The app
  now also uses its administrator access to write this entry.

## 0.5.0

- New: unlocking a door with a keypad code can disarm the Guard, from Home or
  Away. Tick the lock on the app page, under "Locks that disarm the Guard". No
  lock is ticked at first, and only Z-Wave locks work for now.
- This is new: test it with your own lock and Guard before you rely on it.
- Unlocking from inside, with a key or from Home Assistant does not disarm.
- Anyone with a working lock code can disarm the alarm.
- The app now has administrator access to Home Assistant. It uses it for four
  things only: to read your lists of devices, areas and phones, to hear Z-Wave
  lock events, to read the logbook, and to send notifications.
- If the Guard does not answer, the app keeps trying for 15 minutes. It sends a
  message after about 20 seconds, and another when it succeeds or stops trying.
  You can get these messages although the alarm was already off, if the Guard is
  out of contact.
- The Guard is left armed if it was armed again after the unlock, or if the app
  cannot tell.
- Unlocks while the app is stopped are picked up if it is back within 15
  minutes of the unlock. Unlocks while Home Assistant or Z-Wave JS is down are
  missed.
- If you unlock with a code while an arm from Home Assistant is still waiting
  to be sent, the app gives up that arm.
- If Home Assistant shows an arm as failed, the Guard may still act on it a
  little later. Check that the alarm is off.
- Fixed: the old setup forms no longer stay on the app page after setup.

## 0.4.1

- Fixed: Home Assistant commands sometimes took 30 s or more, or failed.
  Upstream v1.1.5 made the app drop the Guard's connection after about 80 s
  of quiet, because the sleeping Guard does not answer connection checks.
  Those checks now wait 5 minutes, longer than the Guard ever stays quiet.
- Arm and disarm are resent once if the Guard reconnects while a command is
  in flight, unless the Guard already acted on it.
- While an arm or disarm is being resent, other Guard commands (panic, Detect
  tests) wait for it, up to about 45 s.
- The app keeps a timestamped log of the Guard's connection (`[sac-tunnel]`).
  It is in the app log and in the Guard logs zip on the app page.

## 0.4.0

- The app is now built on upstream v1.1.5.
- Detect pairing tries the Guard's LAN address first.
- Settings are now sent to the Guard in separate parts: the Guard's own
  settings in one, then the Detects' settings, four Detects at a time.
- After 5 wrong passcodes in 15 minutes, disarming from Home Assistant is
  locked for 15 minutes. The Guard's keypad still works.
- Upstream's setup portal, HomeKit bridge and pairing QR are not part of this
  app.

## 0.3.7

- Arming and disarming from Home Assistant: the Guard's own logs showed what
  it rejects. The arm mode is fine, but it does not accept the actor (who is
  arming) the app sent: method 4. The upstream project changed this to
  method 5 ("remote app") in its v1.1.2; this app was built on an older copy.
  Arm, disarm and panic commands now use method 5. If the Guard still rejects
  the actor, the app tries other actor forms, remembers the one the Guard
  accepts, and logs each attempt. The schema-version retries from 0.3.5 are
  gone: the Guard gave the same answer either way.

## 0.3.6

- New: the app page has a Diagnostics section that downloads the Guard's own
  logs, which the Guard uploads to the app, as a zip of the newest 20 files.
  They are the best chance of learning why the Guard refuses arm and disarm
  commands from Home Assistant: on this Guard's firmware (1.0.1) it calls
  them malformed in every form the app has tried so far.

## 0.3.5

- Arming and disarming from Home Assistant: the Guard called the command
  malformed. Upstream builds it for Guards on firmware 1.4, and this Guard runs
  1.0.1. When the Guard calls a command malformed, the app now tries it in
  older forms, remembers the form the Guard accepts, and logs each attempt.
- Finish setup no longer sends the Guard's built-in Google Assistant setting.
  It was only ever sent switched off, Assistant cannot work without Google's
  servers, and sending it made the Guard restart its connection. With it gone,
  Finish setup can finish with every setting accepted.
- The command log line now also shows the schema version and the argument
  length of each attempt (never the arguments).

## 0.3.4

- Finish setup now sends the remaining settings one at a time after the
  passcodes: time zone, arm settings, alarm settings, motion, intrusion,
  Detects, Nest Tags, Google Assistant, one more security setting, device
  location and Detect chimes. Sent together, the first eight made the Guard restart its connection instead of answering.
  A setting the Guard does not accept is listed and skipped, and the rest are
  still sent once the Guard is connected again. The setup, keys and passcodes
  stages still stop at the first one the Guard does not accept.
- A stage where the Guard restarted its connection instead of answering now
  says so, instead of "No answer from the Guard".
- The app log now shows the Guard's full answer to arm, disarm and panic
  commands, and the Guard's raw alarm and arm state each time it changes, to
  find out why arming from Home Assistant is refused and why arming at the
  keypad does not show in Home Assistant.

## 0.3.3

- Fixed: the passcodes stage ended with "No answer from the Guard". Storing a
  passcode keeps the Guard busy for several seconds, and its answer arrived
  after the gateway had stopped waiting. The gateway now waits up to 30
  seconds for each answer. Press Finish setup again to send the passcode.
- While Finish setup waits for the Guard to connect, the page now says so.

## 0.3.2

- Fixed: live data from the Guard stopped after Finish setup. The settings
  were sent all at once, which made the Guard drop its connection to the app.
- Finish setup now sends the settings in stages: setup complete, then the app
  keys, then the passcodes, then everything else. If the Guard refuses a
  stage, the app stops sending. Stages the Guard already accepted stay
  applied, the refused stage was not applied, and live data comes back on its
  own. The page shows how far it got.
- Settings and user changes, including adding or removing users, reach the
  Guard only when you press **Finish setup** again. A removed user's keypad
  passcode keeps working until then.
- If you are updating from 0.3.1, press **Finish setup** again after updating
  to send the settings in stages, because the Guard did not accept the 0.3.1
  push.
- A push where only some stages were accepted now shows as "partial" rather
  than as a full success.
- The gateway no longer delays the Guard's connection while it waits for
  settings.

## 0.3.1

- Fixed: Finish setup failed to copy the keypad secret with "'WeaveDeviceManager'
  object has no attribute 'ConnectDirectWithAccessToken'". Upstream's code
  called a connection method its openweave patch never added; this version adds
  it. Detect pairing used the same method.

## 0.3.0

- New **Finish setup** panel on the app's page. After enrolment it saves the
  Guard's settings with Home Assistant's time zone, copies the Guard's keypad
  secret, and creates the owner with a Master Passcode. This takes the Guard
  out of "Use your Nest app to begin setup".
- The checklist shows each step, and only ticks "setup complete" once the
  Guard acknowledges the settings. Running it again is safe.
- Fixed: copying the keypad secret and pairing Detects failed on Python 3.10.

## 0.2.3

- Fixed: the app's page was blank in 0.2.2.

## 0.2.2

- The enrol fields no longer make Safari offer saved passwords.

## 0.2.1

- Fixed: enrolment failed with "Common 32" on the Home Assistant host.

## 0.2.0

- Enrol the Guard from the app's page with its address and Entry Key.

## 0.1.1

- The app finds the host's network address itself. The `advertise_host`
  option is now only an override.

## 0.1.0

- First release.
