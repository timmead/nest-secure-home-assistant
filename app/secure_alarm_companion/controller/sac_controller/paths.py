"""Every path the app uses, in upstream's own layout under the /data volume.

The image symlinks /var/lib/nest-guard-controller (upstream's hard-coded root)
to /data/nest-guard-controller, so upstream defaults and this Layout agree.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_ROOT = Path("/data/nest-guard-controller")
ROLES = ("directory", "pairing", "gateway")


@dataclass(frozen=True)
class Layout:
    root: Path

    @classmethod
    def from_env(cls) -> "Layout":
        return cls(Path(os.environ.get("SAC_DATA_ROOT", str(DEFAULT_ROOT))))

    @property
    def identity_dir(self) -> Path:
        return self.root / "service-identity-v2"

    @property
    def owner_root(self) -> Path:
        return self.root / "owner-service-v2"

    @property
    def accounts_dir(self) -> Path:
        return self.owner_root / "accounts"

    @property
    def state_dir(self) -> Path:
        return self.owner_root / "state"

    @property
    def accounts_db(self) -> Path:
        return self.accounts_dir / "accounts.sqlite"

    @property
    def settings_file(self) -> Path:
        return self.accounts_dir / "guard-settings.json"

    @property
    def token_file(self) -> Path:
        return self.accounts_dir / "api-token"

    @property
    def state_file(self) -> Path:
        return self.state_dir / "guard-wdm-state.json"

    @property
    def detects_state_file(self) -> Path:
        # The gateway derives this from dirname(WYSE_WDM_STATE_PATH).
        return self.state_dir / "detects-wdm-state.json"

    @property
    def history_db(self) -> Path:
        return self.state_dir / "guard-history.sqlite"

    @property
    def command_file(self) -> Path:
        # The gateway derives this from dirname(WYSE_WDM_STATE_PATH).
        return self.state_dir / "guard-command.json"

    @property
    def command_result_file(self) -> Path:
        return self.state_dir / "guard-command-result.json"

    @property
    def tunnel_log(self) -> Path:
        """The gateway's own connection log (SAC_TUNNEL_LOG); rotates to <name>.1."""
        return self.state_dir / "sac-tunnel.log"

    @property
    def guard_addr_file(self) -> Path:
        """The Guard's LAN address as the gateway last saw it (SAC_GUARD_ADDR_FILE)."""
        return self.state_dir / "guard-addr.json"

    @property
    def certs_dir(self) -> Path:
        return self.owner_root / "gateway" / "certs"

    @property
    def sac_dir(self) -> Path:
        return self.root / "sac"

    @property
    def provisioning_file(self) -> Path:
        return self.sac_dir / "provisioning.json"

    @property
    def enrolled_file(self) -> Path:
        return self.sac_dir / "enrolled.json"

    @property
    def nsr_env_file(self) -> Path:
        # /etc/nest-secure-resurrection.env is a symlink to this file (Dockerfile).
        return self.sac_dir / "nsr.env"

    @property
    def guard_file(self) -> Path:
        return self.sac_dir / "guard.json"

    @property
    def arm_history_file(self) -> Path:
        return self.sac_dir / "arm-history.json"

    @property
    def pending_disarm_file(self) -> Path:
        return self.sac_dir / "pending-disarm.json"

    @property
    def lock_links_file(self) -> Path:
        return self.sac_dir / "lock-links.json"

    @property
    def gateway_settings_file(self) -> Path:
        # The settings the gateway pushes; written by settings_push, removed after each stage.
        return self.sac_dir / "gateway-settings.json"

    @property
    def detect_settings_file(self) -> Path:
        # What the gateway sends to Detects, and which may connect; written by detect_settings.
        return self.sac_dir / "detect-settings.json"

    @property
    def delivery_file(self) -> Path:
        # What the Guard has accepted; written by outbox. Holds a key, never a PIN.
        return self.sac_dir / "delivery.json"

    @property
    def people_file(self) -> Path:
        # Which Guard user belongs to whom in Home Assistant; written by people. No PINs.
        return self.sac_dir / "people.json"

    @property
    def rooms_file(self) -> Path:
        # The areas of Home Assistant and which one each device is in; written by rooms.
        return self.sac_dir / "rooms.json"

    @property
    def jobs_file(self) -> Path:
        # The last job of each kind, without its parameters; written by jobs.
        return self.sac_dir / "jobs.json"

    @property
    def push_result_file(self) -> Path:
        return self.sac_dir / "settings-push.json"

    @property
    def bdx_dir(self) -> Path:
        """Files the Guard uploads over BDX (its own logs); written by the gateway."""
        return self.state_dir / "bdx"

    def role_dir(self, role: str) -> Path:
        if role not in ROLES:
            raise ValueError(f"unknown role {role!r}")
        return self.owner_root / role
