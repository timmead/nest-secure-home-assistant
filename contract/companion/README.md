# Contract with the iOS app

What the integration offers over Home Assistant's websocket, version 1.

| File | Holds |
|---|---|
| `commands.yaml` | Every command, who may call it, and the names of its schemas |
| `schema.yaml` | JSON Schema for parameters, answers, events and errors |
| `examples/` | What a real run answered. Clients test their decoding with these |

`tests/integration/test_companion_contract.py` compares all three with the integration and the app, so they cannot drift apart. After an intended change, write the examples again and review the difference:

```bash
SAC_RECORD=1 python -m pytest -c tests/integration/pytest.ini tests/integration/test_companion_contract.py
```

**Call a command:** send `{"id": 5, "type": "secure_alarm_companion/arm", "params": {"mode": "home"}}`. Parameters always go inside `params`.

**PINs in logs:** the integration and the app never log parameters. Home Assistant itself logs every websocket message, PINs included, if someone sets `homeassistant.components.websocket_api` to debug level. It does so for every integration, and the integration cannot prevent it.

**Develop against a simulated Guard**, on the computer with this repository and after `scripts/fetch-upstream.sh`:

```bash
python -u -m contract.simulator --controller-port 8099 --control-port 8098 --workdir /tmp/sac-sim --empty
```

This runs the app before setup, and its page is at <http://127.0.0.1:8099/>. Enrolment and pairing a Detect accept any Entry Key except `BADKEY`. To change how the Guard answers settings (`accept`, `refuse`, `silent`, `reconnect`):

```bash
curl --json '{"mode": "refuse"}' http://127.0.0.1:8098/sim/push
```

## Changing it

- New fields, enum values and commands need no new version. Clients must ignore what they do not know.
- A change that an older client cannot ignore raises `CONTRACT_VERSION`. The version before it stays served.
