# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
import pytest

from openviking.server.config import ServerConfig


@pytest.mark.parametrize(
    "settings, host",
    [
        ({"root_api_key": "k"}, "0.0.0.0"),
        ({"auth_mode": "api_key", "root_api_key": "k"}, "0.0.0.0"),
        ({}, "127.0.0.1"),
        ({"auth_mode": "dev"}, "127.0.0.1"),
        ({"auth_mode": "trusted", "root_api_key": "k"}, "127.0.0.1"),
        ({"root_api_key": "k", "host": "127.0.0.1"}, "127.0.0.1"),
        ({"auth_mode": "trusted", "root_api_key": "k", "host": "0.0.0.0"}, "0.0.0.0"),
    ],
)
def test_only_servers_that_ask_for_keys_listen_on_the_network(settings, host):
    assert ServerConfig(**settings).host == host
