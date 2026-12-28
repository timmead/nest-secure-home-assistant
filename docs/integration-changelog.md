# Integration changelog

Release notes for the Home Assistant integration (`custom_components/secure_alarm_companion`). The app has its own changelog, `app/secure_alarm_companion/CHANGELOG.md`. Each `## <version>` section becomes the notes of the GitHub release `v<version>` that HACS offers. See [releasing.md](releasing.md).

## 0.6.0

- Lets the iOS app add, change and remove Tags. Needs version 0.13.0 of the app.

## 0.5.0

- Lets the iOS app add, change and remove Detects. Needs version 0.12.0 of the app.
- A Detect that is removed in the app also disappears from Home Assistant, with its entities. A new name is taken over, unless you gave the device a name of your own in Home Assistant.
- A new Detect no longer gets the area *Entryway* by itself. It gets the one you choose when you add it.

## 0.4.1

- The repair issues name the new screens of the app's page, which version 0.11.0 of the app brings.
- The devices are now called *Guard* and *Detect*, without the maker's name. The entity IDs you have stay as they are; a new installation gets `alarm_control_panel.guard`. A name you gave a device yourself stays too.

## 0.4.0

- **The area of the Guard's device is now the Guard's room,** and the same goes for each Detect. Change the area on the device's page and the Guard is told; change the room in the app or in the iOS app and the area follows. Needs version 0.10.0 of the app.
- If you had chosen the Guard's room in the app, it becomes the Guard's area once, if there is an area of that name and the Guard has none yet.

## 0.3.2

- Fixed: the iOS app can find Home Assistant again after its address has changed, also when its address was typed in to sign in. Nothing changes for your entities.

## 0.3.1

- Changed: tells the coming iOS app at once when an administrator changes who may disarm. Nothing changes for your entities.
- New: a command for the iOS app that lists what has happened to the alarm lately and who did it, to users who may see the alarm panel.

## 0.3.0

- **Changes who can disarm.** With app 0.9.0, only administrators can disarm from a dashboard, a script or the phone, until you allow others in the app under *People*. After the update, Home Assistant lists under *Repairs* who can no longer disarm. Automations are not checked, and neither are Apple Home through Home Assistant's HomeKit bridge and Home Assistant's own accounts, such as add-ons and Nabu Casa's voice assistants.
- Changed: the Guard's history now names the person who armed or disarmed without a code, if they have a PIN. It said "Home Assistant" for everyone.
- New: tells the app who exists in Home Assistant, so that a PIN belongs to a Home Assistant user. Deleting or deactivating the user also stops their PIN at the Guard's keypad. This needs app 0.9.0.
- New: a repair issue appears if none of the people with a PIN exist any more, for example after a new installation. No PIN is removed in that case.
- New: commands for the iOS app to manage people and their PINs, for administrators only.

## 0.2.0

- New: the commands, live updates and sign-in page that the coming iOS app will use. Users see and control what their Home Assistant permissions for the alarm panel allow, and only administrators can set up or change the Guard. Managing the Guard this way needs app 0.7.0. Nothing changes for your entities.
- Changed: with app 0.7.0 the app's state arrives at once instead of every 30 seconds.

## 0.1.6

- New: a repair issue appears when the Guard has refused a PIN change, or has not confirmed one within 15 minutes, because a removed or changed PIN may still work at its keypad. This needs app 0.6.0.

## 0.1.5

- Fixed: the Guard's Problem sensor stayed OK when the Guard lost mains power. It now turns on, and its `issues` attribute lists "Mains power disconnected". This needs app 0.5.2, which also corrects the Mains power and Backup battery sensors while the Guard is unplugged.

## 0.1.4

- Changed: arming and disarming now wait up to 60 seconds for an answer (was 20). If the Guard's link stalls and it reconnects, the app resends the command once, unless the Guard already carried it out; the longer wait lets that resend finish.

## 0.1.3

- Changed: after five wrong passcodes in 15 minutes, disarming from Home Assistant is locked for 15 minutes. Home Assistant now says so ("Too many wrong passcodes...") instead of showing a generic error. The keypad on the Guard still works.
- Changed: the integration now waits up to 150 seconds without any sign of life from the app before it treats the live connection as lost and reconnects. It was 45 seconds, which could cause needless reconnects.

## 0.1.2

- Fixed: arming the Guard at its keypad did not show in Home Assistant, which kept showing Disarmed. The Guard reports armed in its arm mode, while the separate arm state it reports stayed at its disarmed value. The alarm panel now follows the arm mode, and uses the arm state only to show the exit delay.

## 0.1.1

- Fixed: the Guard showed up as a Nest Detect called "Door Sensor", with Door, Motion, Battery health and Temperature entities. The Guard reports facts about itself, and the app listed it as a Detect. The integration now never treats the Guard's own node as a Detect. Once the Guard is seen with live data, it removes the extra entities left by 0.1.0 and restores the Guard's name and model.

## 0.1.0

- First release: the Guard as an alarm panel, its sensors and the Detects, with live updates from the Secure Alarm Companion app.
