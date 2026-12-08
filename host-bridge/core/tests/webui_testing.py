"""Test helper: the web page asks for a password on every visit (set at the first one), so tests that use the page
get a browser that has set one and is signed in. Importing this module installs that client for every Flask app the
tests make; tests of the sign-in itself use FlaskClient (flask.testing) directly."""

from __future__ import annotations

import json
import os
from pathlib import Path

from flask import Flask
from flask.testing import FlaskClient
from werkzeug.security import generate_password_hash

TEST_PASSWORD = "test-password"


def sign_in(client: FlaskClient, password_hash: str) -> FlaskClient:
    """Marks the client's browser signed in for a password with this hash (for tests that give load_cfg a config)."""
    client._signed_in = True
    with client.session_transaction() as sess:
        sess.permanent = True
        sess["webui_authenticated"] = True
        sess["webui_pw"] = password_hash[-16:]
    return client


class SignedInClient(FlaskClient):
    def open(self, *args, **kwargs):
        if not getattr(self, "_signed_in", False):
            self._signed_in = True
            cfg_env = os.environ.get("WEBUI_CONFIG")
            if cfg_env:
                path = Path(cfg_env)
                cfg = json.loads(path.read_text()) if path.exists() else {}
                if not cfg.get("webui_password_hash"):
                    cfg["webui_password_hash"] = generate_password_hash(TEST_PASSWORD)
                    cfg["webui_auth_enabled"] = True
                    path.write_text(json.dumps(cfg))
                with self.session_transaction() as sess:
                    sess.permanent = True
                    sess["webui_authenticated"] = True
                    sess["webui_pw"] = cfg["webui_password_hash"][-16:]
        return super().open(*args, **kwargs)


Flask.test_client_class = SignedInClient
