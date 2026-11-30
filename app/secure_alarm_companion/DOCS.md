# Secure Alarm Companion

This app runs a local service that talks to Nest Secure alarm hardware (Guard, Detect, Tag) without any cloud account. It exposes a local API and a status page inside Home Assistant.

## Disclaimer

This project is not affiliated with, endorsed by or sponsored by Google or Nest. It is not a monitored alarm system: nobody is notified if it fails, and it must not be your only protection.

## Before you start

Give the Home Assistant host a fixed LAN IP address and enter it as *Advertised host* in the app configuration. The Guard is told to connect to that address.

## Recovery after a crash

Turn on *Start on boot* and *Watchdog* on the app's Info tab. Watchdog is off by default, and without it the Supervisor does not restart the app after a crash or a reboot of the host.

## Ports

The app listens on ports 11095 to 11097, TCP and UDP, on the LAN. Never forward these ports to the internet.

## State

- `UNPROVISIONED`: waiting for the Guard's IDs.
- `PROVISIONED`: the Weave services are running.
- `ENROLLED`: the Guard has connected.
- `FAULT`: something is wrong; the reason is shown on the app's page.

## Manual provisioning

Enter the Guard node ID and fabric ID from upstream's BLE provisioning output on the app's page. The wizard and phone-relay provisioning arrive in a later release.

## Backups

Backups contain the service's private keys and the Guard passcodes. Store them as carefully as a password.
