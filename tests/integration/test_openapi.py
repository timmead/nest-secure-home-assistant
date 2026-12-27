import json
from pathlib import Path

import aiohttp
import jsonschema
import pytest
import yaml

from custom_components.secure_alarm_companion.api import PATHS, SacClient

REPO = Path(__file__).resolve().parents[2]
SPEC = yaml.safe_load((REPO / "contract/openapi.yaml").read_text())


def validator(name):
    # OpenAPI 3.1 schemas are JSON Schema 2020-12; resolve #/components/schemas/... refs.
    schema = {"$ref": f"#/components/schemas/{name}", "components": SPEC["components"]}
    return jsonschema.Draft202012Validator(schema)


FIXTURES = [
    ("health.json", "Health"), ("status_disarmed.json", "Status"),
    ("status_armed_home.json", "Status"), ("status_armed_away.json", "Status"),
    ("status_arming_away.json", "Status"), ("status_prealarming.json", "Status"),
    ("status_alarming.json", "Status"), ("status_offline.json", "Status"),
    ("users.json", "UsersResponse"), ("users_two.json", "UsersResponse"),
    ("create_user.json", "UserResponse"), ("arm_result.json", "CommandResult"),
    ("disarm_invalid_pin.json", "CommandError"),
    ("disarm_pin_locked_out.json", "CommandError"),
]


@pytest.mark.parametrize(("fixture", "schema"), FIXTURES)
def test_fixture_matches_schema(fixture, schema):
    validator(schema).validate(json.loads((REPO / "contract/fixtures" / fixture).read_text()))


def test_client_paths_are_in_the_spec():
    assert set(PATHS.values()) <= set(SPEC["paths"])


async def test_live_responses_match(sim):
    async with aiohttp.ClientSession() as session:
        client = SacClient(session, sim.host, sim.port, sim.token)
        validator("Status").validate(await client.get_status())
        validator("UsersResponse").validate({"users": await client.get_users()})
        await client.arm("HOME_AND_GUARDING", None)
        validator("History").validate({"events": await client.get_history("security", 5)})
        validator("User").validate(await client.create_user("Spec Check", "13572468", "Family"))
