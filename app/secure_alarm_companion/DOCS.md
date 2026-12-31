# Secure Alarm Companion

This app runs a local service that talks to Nest Secure alarm hardware (Guard, Detect, Tag) without any cloud account. It exposes a local API and a status page inside Home Assistant.

## Disclaimer

This project is not affiliated with, endorsed by or sponsored by Google or Nest. It is not a monitored alarm system: nobody is notified if it fails, and it must not be your only protection.

## Before you start

Give the Home Assistant host a fixed LAN IP address, for example with a DHCP reservation in your router. The app detects this address and shows it on its page before setup; the Guard is told to connect to it. If the address later changes, the app page shows a fault.

Only if the detected address is wrong (for example on a host with several networks), set *Advertised host (override)* in the app configuration. It is hidden until you turn on *Show unused optional configuration options*.

## Recovery after a crash

Turn on *Start on boot* and *Watchdog* on the app's Info tab. Watchdog is off by default, and without it the Supervisor does not restart the app after a crash or a reboot of the host.

## Ports

The app listens on ports 11095 to 11097, TCP and UDP, on the LAN. Never forward these ports to the internet.

## State

- `UNPROVISIONED`: waiting for the Guard's IDs.
- `PROVISIONED`: the Weave services are running.
- `ENROLLED`: the Guard has connected.
- `FAULT`: something is wrong; the reason is shown on the app's page.

Once the Guard is set up, the page opens on the alarm. *Support*, under the settings symbol at the top right, shows this state, the addresses and the version.

Arming and disarming on the page follow the same rules as a dashboard: *Off* asks for a PIN if you may only disarm with one.

## Setting up the Guard

1. **Wi-Fi and IDs, over Bluetooth, from a Mac or Linux computer near the Guard.** From a clone of this repository (with `scripts/fetch-upstream.sh` run once):

   ```
   python3 -m venv ~/sac-ble && ~/sac-ble/bin/pip install bleak
   ~/sac-ble/bin/python scripts/hw/ble_provision.py
   ```

   It asks for your Wi-Fi name and password and the Guard's Entry Key before it connects, and prints `NSR_GUARD_NODE_ID` and `NSR_FABRIC_ID` at the end. If the scan does not find the Guard, add `--scan-seconds 30`. A Guard that says "there was a problem setting up Wi-Fi" at the end may still have joined: check your router's device list.
2. **IDs.** Enter both IDs on the app's page and press *Continue*. The app saves them once.
3. **Enrol.** In the next step, enter the Guard's IP address (from your router) and the Entry Key, and press *Enrol*. It can take two minutes. If it fails, open *Details* and include its contents in a bug report; they never contain the Entry Key.
4. **Finish setup.** In the last step, enter the owner's name and a Master Passcode (4 to 8 digits) and press *Finish setup*. The app saves the Guard's settings with Home Assistant's time zone, copies the Guard's keypad secret, creates the owner, and waits for the settings to reach the Guard. The Guard then stops asking for its original app, and the Master Passcode works at its keypad. Test it at the Guard's keypad afterwards.

   If the step gives up, because the Guard is not connected, is armed or refused something, the reason is shown and the app keeps trying by itself.

After enrolment the app follows the Guard's address automatically. This host's address must not change after enrolment; if it does, enrol the Guard again.

## Settings on the Guard

The app keeps the Guard's settings the same as the saved ones. You never need to press anything after a change: *Finish setup* is only for the first time.

- **PINs and Tags** (new, changed, removed, or switched by a schedule) go out within seconds, also while the alarm is armed. The Guard takes them one push at a time, so allow a minute.
- **Other settings** wait until the alarm is off.
- **Nothing** is sent during the arming countdown, an entry delay or an alarm, or while the Guard is not connected. It goes out afterwards.

The options are on the app's page under *Settings*, *Alarm options*. Each change is saved at once. The Guard can only set off the alarm for breaking glass while *Guard listens for glass breaks* is on.

### Detects

Add a Detect on the app's page under *Settings*, *Detects*, or in the iOS app:

1. Turn the alarm off.
2. New Detect: pull out its battery tab. Used before: hold its button for about 15 seconds, until its light is yellow, then let go.
3. Wait until its light pulses blue, and keep it close to the Guard.
4. Enter the Entry Key, the 6 characters on its back, and choose its placement, name and room. The key is used once and never stored.

Pairing takes up to a few minutes. If it fails, the page says at which step and what to try. The same screens change a Detect's settings and remove it. To pair a removed Detect again, reset it first, as in step 2.

There is no open and close test yet. A Detect that has been reset may need one before it reports a door or window correctly.

### Tags

A Tag turns the alarm off when it is held to the Guard. Add one with the iOS app, under *Settings*, *Tags*, *Add a Tag*: hold it to the top of the iPhone's back, then choose whose it is and give it a name. The app's page cannot read a Tag, but it can rename it, give it to somebody else, disable it and remove it.

A Tag belongs to a person who has a PIN, and the Guard records that person when it is used. It works at the same times as the PIN. Removing the PIN also removes the person's Tags. There can be up to 10 Tags.

If you lose a Tag, remove it. The screen says so if the Guard has not confirmed the change; until then the Tag may still work.

### Rooms

The room of the Guard and of each Detect is the area of its device in Home Assistant. You can set it on the device's page there, on the app's page under *Settings*, *Rooms*, or in the iOS app. Add or rename areas in Home Assistant, under *Settings*, *Areas*.

The Guard and the Detects can only say the names that were recorded for them: Attic, Basement, Bathroom, Bedroom, Den, Dining Room, Downstairs, Entryway, Family Room, Garage, Guest House, Guest Room, Hallway, Kids Room, Kitchen, Living Room, Master Bedroom, Office, Shed and Upstairs. For any other area, the app looks for one in this order:

1. One of these names among the area's aliases. Add one to decide for yourself.
2. A similar name from the app's list, such as *Lounge* for "Living Room", also with a number, an owner or another word in front: *Bedroom 2*, *Ann's Bedroom* and *Blue Bedroom* are "Bedroom".

If nothing fits, the name is sent as text and is not spoken.

The app's page says so only when something needs attention, on the screen it is about. Until the Guard confirms a removal or a change, *People and PINs* says that the old PIN may still work. If a PIN change is refused, or is not confirmed within 15 minutes, Home Assistant shows a repair issue.

A setting the Guard refuses is tried again only when it changes or when you press *Try again* there. *Force config update*, under *Support*, is for when the Guard's settings seem wrong although the page reports no problem. After an update from 0.5.3 or older, everything is sent once, because the app does not know what the Guard has.

The Guard's built-in Google Assistant setting is never sent: Assistant cannot work without Google's servers, and sending it made the Guard restart its connection.

## Locks paired with the Guard

**This is new in 0.5.0, and unlocking from inside is new in 0.14.0. Unlocking from inside has not been tried on a real lock yet. Test with your own lock and Guard before you rely on either:**

- With a code: arm the Guard, unlock, and check at the Guard that the alarm is off.
- From inside: do the same with the Guard armed Home, during the times you chose.

Unlocking a door can disarm the Guard. Once the Guard is enrolled, open *Settings*, *Locks* on the app's page. Each lock has two settings, and each works without the other:

- *Disarm when unlocked with a code*: a code entered at the lock's keypad disarms the Guard, whether it is armed Home or Away.
- *Disarm when unlocked from inside*: turning the knob disarms the Guard. It is meant only for a Guard armed Home (rare exceptions are below), at the times you choose.

Both are off at first. Only locks connected through Home Assistant's Z-Wave JS integration work for now; other locks are listed but cannot be ticked.

### Unlocking from inside

This is for leaving in the morning while the Guard is armed Home.

**The risk:** during the chosen times, anyone who can turn the knob switches the alarm off, if the app knows of no alarm running yet. They need not get in: reaching the knob, for example through a broken pane, is enough. Once an unlock has counted, the app keeps trying for up to 15 minutes, so it can also switch off a full alarm or a panic that starts afterwards.

When you turn the setting on, it is set to every day, *From* 07:00, *Until* 11:00. Change the days and times as you like. Turning it off and on again puts these back.

- The time of the unlock is what counts, in Home Assistant's time zone. A retry may go out after the end time. Until the app knows the time zone, unlocking from inside does not disarm, and the page says so. Such an unlock may still count if the zone is read within about 15 minutes.
- The start time counts and the end time does not. The times may go past midnight. The day is then the day of the unlock: with 22:00 to 02:00 and only Monday chosen, it works early on Monday and late on Monday, but not early on Tuesday.
- When you turn the setting on, or change its days or times, only later unlocks count.
- When you turn the knob, the Guard must be armed Home, with no alarm, entry countdown or panic already running. The app must also know this, so it needs to have heard from the Guard in about the last 3 minutes.
- Opening the door may start the entry countdown. What matters is when the app learns of the countdown from the Guard. If that is before the lock's report arrives, the unlock does nothing and the countdown runs on. If it is later, the disarm goes on. Know your Guard passcode.
- It does not disarm a Guard that is armed Away. After you arm to Away from Home Assistant, the app holds an inside unlock back until the Guard has reported that arm, and then leaves it armed.
- After a panic from Home Assistant, unlocking from inside does not disarm for 15 minutes, unless the Guard refused the panic.
- **Rare cases are left:** the Guard is out of contact, and before it reports again somebody arms it Away at its keypad, or an alarm starts. For up to about 3 minutes, the app still believes that the Guard is armed Home and quiet. If the knob is turned then, the app can switch Away or that alarm off.
- The lock reports a key the same way as the knob, so unlocking with a key can count too.
- If an unlock from inside does not count, nothing happens and there is no message. The app's log often says why.

A code still disarms at any time, if that lock's code setting is on.

### What to expect

- **What does not disarm:** unlocking from Home Assistant never does. Unlocking from inside, with the knob or a key, does not unless that setting is on.
- **Who can disarm:** anyone with a working code for a lock with the code setting on. During the chosen times, also anyone who can turn the knob, or has a key, of a lock with the inside setting on. They do not need a Guard passcode, and the lockout after wrong passcodes does not stop them.
- **Afterwards:** the Guard stays off for everyone until somebody arms it again.

**If the Guard does not answer,** the app keeps trying for 15 minutes after the unlock, also across a restart of the app. After an unlock from inside, it is more careful: if the Guard is out of contact, it sends once and then waits to hear from the Guard. If the Guard is still not disarmed after about 20 seconds, you get a message, and another one when it is disarmed or the app stops trying. After a restart, the app sends nothing until it has heard from the Guard again.

You can get these messages although the alarm was already off:

- "Still trying", and 15 minutes after the unlock "could not be disarmed", if the Guard is out of contact: the app cannot see that it is off;
- "Still trying", if the app has just restarted and has not heard from the Guard yet, or if an arm sent from Home Assistant shortly before got no answer: the app waits until it is sure.

Messages appear in Home Assistant's notifications. To get them on a phone too, choose it under *Notify*.

**Which lock it was.** When the app disarms the Guard, it adds an entry to the Guard's activity in Home Assistant, such as "disarmed by Front Door Lock (code slot 1)", or with "(from inside)" instead of the slot. Home Assistant's own "Disarmed" entry stays beside it. The slot is missing for a code unlock that the app missed at first, for example while it was restarting. There is no entry if the Guard had last reported the alarm as off, if the Guard never confirmed the app's disarm, or if Home Assistant could not be reached at that moment.

**The Guard is left armed when:**

- it was armed again after the unlock, and the app is sure of the order: you armed it from Home Assistant after the unlock, or the app was in contact with the Guard when it was armed. You get a message only if you were already told that the app was still trying;
- after a code unlock, the app cannot tell whether it was armed before or after the unlock, for example because the Guard was out of contact, because you have only just turned on the code setting, or because an arm was sent from Home Assistant less than a minute earlier. You get a message;
- after an unlock from inside, the Guard turns out to be armed Away, or to have been armed or disarmed in the meantime and be armed now. You get a message only if you were already told that the app was still trying;
- 15 minutes have passed without success. You get a message;
- the app never learned of the unlock. After a restart, an update or a backup, the app looks in Home Assistant's logbook for unlocks in the last 15 minutes.

  An unlock from inside made while the app was not running does nothing, because the app does not know whether the Guard was armed Home then. Any unlock while Home Assistant or Z-Wave JS is down is missed, and so is an older one. The app does not guess from the door being unlocked.

So do not rely on this alone: know your Guard passcode, and check the Guard if the door was unlocked during an outage.

If you unlock with a code while an arm from Home Assistant is still waiting to be sent to the Guard, the app gives up that arm, and Home Assistant shows an error for it. An unlock from inside never does that: it waits for the arm instead.

**When arming fails:** whenever Home Assistant shows that arming failed, with or without an unlock, the Guard may still act on it a little later. If you want the alarm off, check at the Guard that it is off.

**Access to Home Assistant.** For this the app has administrator access to Home Assistant. It uses it for six things only:

1. to read the lists of entities, devices, areas and notification actions, to show your locks and phones and to find the Guard;
2. to listen for Z-Wave JS notification events, which report unlocks with a code and from inside;
3. to read the logbook, for unlocks it missed;
4. to send you notifications;
5. to write the activity entry that says which lock disarmed the Guard;
6. to read Home Assistant's time zone, for the times of unlocking from inside.

## The Guard's logs

The Guard uploads its own log files to the app from time to time. The gateway keeps them under `owner-service-v2/state/bdx/` in the app's data. *Support* on the app page downloads the newest 20 as a zip. They come from the Guard itself and may include your network details, so look before sharing them.

## Wrong passcodes

After 5 wrong passcodes in 15 minutes, disarming from Home Assistant is locked for 15 minutes (the app answers 429 `PIN_LOCKED_OUT`). The Guard's keypad is not affected and still works.

## Backups

Backups contain the service's private keys and the Guard passcodes. Store them as carefully as a password.
