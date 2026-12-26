"""The iOS app's own client, against a real Home Assistant and the simulated Guard.

scripts/test-ios-client.sh builds the client (ios/CompanionKit, companion-probe) and runs these.
"""
from tests.integration.conftest import (app_sim, auto_enable_custom_integrations,  # noqa: F401
                                        empty_sim, sim)
