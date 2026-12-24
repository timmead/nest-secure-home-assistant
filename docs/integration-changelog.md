# Integration changelog

Release notes for the Home Assistant integration (`custom_components/secure_alarm_companion`). The app has its own changelog, `app/secure_alarm_companion/CHANGELOG.md`. Each `## <version>` section becomes the notes of the GitHub release `v<version>` that HACS offers. See [releasing.md](releasing.md).

## 0.1.2

- Fixed: arming the Guard at its keypad did not show in Home Assistant, which kept showing Disarmed. The Guard reports armed in its arm mode, while the separate arm state it reports stayed at its disarmed value. The alarm panel now follows the arm mode, and uses the arm state only to show the exit delay.

## 0.1.1

- Fixed: the Guard showed up as a Nest Detect called "Door Sensor", with Door, Motion, Battery health and Temperature entities. The Guard reports facts about itself, and the app listed it as a Detect. The integration now never treats the Guard's own node as a Detect. Once the Guard is seen with live data, it removes the extra entities left by 0.1.0 and restores the Guard's name and model.

## 0.1.0

- First release: the Guard as an alarm panel, its sensors and the Detects, with live updates from the Secure Alarm Companion app.
