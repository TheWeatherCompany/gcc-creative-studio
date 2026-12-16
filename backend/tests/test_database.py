# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Tests for Database."""


import importlib.util
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import alembic
import pytest
from google.cloud.sql.connector import IPTypes

from src.config.config_service import config_service
from src.database import (
    DatabaseConnector,
    WorkerDatabase,
    cleanup_connector,
    get_conn_string,
    get_connection,
    get_db,
)


def test_get_conn_string_proxy():
    with patch.object(config_service, "USE_CLOUD_SQL_AUTH_PROXY", True):
        with (
            patch.object(config_service, "DB_USER", "u"),
            patch.object(
                config_service,
                "DB_PASS",
                "p",
            ),
            patch.object(config_service, "DB_HOST", "h"),
            patch.object(
                config_service,
                "DB_PORT",
                "5432",
            ),
            patch.object(
                config_service,
                "DB_NAME",
                "d",
            ),
        ):
            res = get_conn_string()
            assert "u:p@h:5432/d" in res


def test_get_conn_string_instance():
    with (
        patch.object(config_service, "USE_CLOUD_SQL_AUTH_PROXY", False),
        patch.object(
            config_service,
            "INSTANCE_CONNECTION_NAME",
            "inst",
        ),
    ):
        res = get_conn_string()
        assert res == "postgresql+asyncpg://"


def test_get_conn_string_fallback():
    with (
        patch.object(config_service, "USE_CLOUD_SQL_AUTH_PROXY", False),
        patch.object(
            config_service,
            "INSTANCE_CONNECTION_NAME",
            None,
        ),
        patch.object(config_service, "DB_USER", "u"),
        patch.object(
            config_service,
            "DB_PASS",
            "p",
        ),
        patch.object(config_service, "DB_HOST", "h"),
        patch.object(
            config_service,
            "DB_PORT",
            "5432",
        ),
        patch.object(
            config_service,
            "DB_NAME",
            "d",
        ),
    ):
        res = get_conn_string()
        assert "u:p@h:5432/d" in res


@pytest.mark.anyio
async def test_get_connection_proxy():
    with patch.object(config_service, "USE_CLOUD_SQL_AUTH_PROXY", True):
        with patch("asyncpg.connect", new_callable=AsyncMock) as mock_connect:
            mock_connect.return_value = "mock_conn_proxy"
            res = await get_connection()
            assert res == "mock_conn_proxy"


@pytest.mark.anyio
async def test_get_connection_local_no_instance():
    with (
        patch.object(config_service, "USE_CLOUD_SQL_AUTH_PROXY", False),
        patch.object(
            config_service,
            "INSTANCE_CONNECTION_NAME",
            None,
        ),
        patch("asyncpg.connect", new_callable=AsyncMock) as mock_connect,
    ):
        mock_connect.return_value = "mock_conn_local"
        res = await get_connection()
        assert res == "mock_conn_local"


@pytest.mark.anyio
async def test_get_connection_cloud_sql():
    with (
        patch.object(config_service, "USE_CLOUD_SQL_AUTH_PROXY", False),
        patch.object(
            config_service,
            "INSTANCE_CONNECTION_NAME",
            "projects/p/locations/l/instances/i",
        ),
    ):
        mock_connector = AsyncMock()
        mock_connector.connect_async = AsyncMock(return_value="cloud_conn")

        # Patch DatabaseConnector singleton get_instance
        with patch.object(DatabaseConnector, "get_instance") as mock_inst:
            mock_inst_obj = MagicMock()
            mock_inst_obj.get_connector.return_value = mock_connector
            mock_inst.return_value = mock_inst_obj

            res = await get_connection()
            assert res == "cloud_conn"


@pytest.mark.anyio
async def test_cleanup_connector():
    with patch.object(DatabaseConnector, "get_instance") as mock_inst:
        mock_inst_obj = MagicMock()
        mock_inst_obj.cleanup = AsyncMock()
        mock_inst.return_value = mock_inst_obj

        await cleanup_connector()
        mock_inst_obj.cleanup.assert_called_once()


@pytest.mark.anyio
async def test_worker_database_local():
    with patch.object(config_service, "INSTANCE_CONNECTION_NAME", None):
        # WorkerDatabase creates Engine and sessionmaker
        async with WorkerDatabase() as sessionmaker:
            assert sessionmaker is not None


@pytest.mark.anyio
async def test_worker_database_cloud_sql():
    with (
        patch.object(config_service, "INSTANCE_CONNECTION_NAME", "inst"),
        patch.object(
            config_service,
            "USE_CLOUD_SQL_AUTH_PROXY",
            False,
        ),
    ):
        # We need to mock the Connector itself that gets initialized inside __aenter__
        # Or mock the AsyncEngine creation inside
        with (
            patch("src.database.create_async_engine") as mock_create_engine,
            patch(
                "src.database.Connector",
            ) as mock_connector_cls,
        ):
            mock_create_engine.return_value = AsyncMock()
            mock_connector_inst = MagicMock()
            mock_connector_inst.close_async = AsyncMock()
            mock_connector_inst.connect_async = AsyncMock()
            mock_connector_cls.return_value = mock_connector_inst

            async with WorkerDatabase() as sessionmaker:
                assert sessionmaker is not None
                creator = mock_create_engine.call_args.kwargs["async_creator"]
                await creator()
                mock_connector_inst.connect_async.assert_called_once()


def test_database_connector_singleton():
    inst1 = DatabaseConnector.get_instance()
    inst2 = DatabaseConnector.get_instance()
    assert inst1 is inst2


def test_get_db_yields():
    # get_db is AsyncGenerator
    gen = get_db()
    assert gen is not None


def test_pool_settings():
    from src.database import POOL_SETTINGS

    assert POOL_SETTINGS["pool_pre_ping"] is True
    assert POOL_SETTINGS["pool_recycle"] == 1800
    assert POOL_SETTINGS["pool_size"] == 10
    assert POOL_SETTINGS["max_overflow"] == 20
    assert POOL_SETTINGS["pool_timeout"] == 30.0


@pytest.mark.anyio
async def test_worker_database_pool_settings():
    with (
        patch.object(config_service, "INSTANCE_CONNECTION_NAME", "inst"),
        patch.object(config_service, "USE_CLOUD_SQL_AUTH_PROXY", False),
    ):
        with (
            patch("src.database.create_async_engine") as mock_create_engine,
            patch("src.database.Connector") as mock_connector_cls,
        ):
            mock_create_engine.return_value = AsyncMock()
            mock_connector_inst = MagicMock()
            mock_connector_inst.close_async = AsyncMock()
            mock_connector_cls.return_value = mock_connector_inst

            async with WorkerDatabase():
                pass

            mock_create_engine.assert_called_once()
            kwargs = mock_create_engine.call_args.kwargs
            assert kwargs.get("pool_pre_ping") is True
            assert kwargs.get("pool_recycle") == 1800
            assert kwargs.get("pool_size") == 5
            assert kwargs.get("max_overflow") == 10
            assert kwargs.get("pool_timeout") == 30.0


# Each connector call site reads DB_IP_TYPE on its own, so each gets its own
# test: hardcoding an IP type again at any one of them turns only its test red.
_IP_TYPES = [("PUBLIC", IPTypes.PUBLIC), ("PRIVATE", IPTypes.PRIVATE)]


@pytest.mark.anyio
@pytest.mark.parametrize(("setting", "expected"), _IP_TYPES)
async def test_get_connection_dials_the_configured_ip_type(setting, expected):
    mock_connector = MagicMock()
    mock_connector.connect_async = AsyncMock(return_value="cloud_conn")
    with (
        patch.object(config_service, "USE_CLOUD_SQL_AUTH_PROXY", False),
        patch.object(config_service, "INSTANCE_CONNECTION_NAME", "p:r:i"),
        patch.object(config_service, "DB_IP_TYPE", setting),
        patch.object(DatabaseConnector, "get_instance") as mock_inst,
    ):
        mock_inst.return_value.get_connector.return_value = mock_connector
        await get_connection()

    assert mock_connector.connect_async.call_args.kwargs["ip_type"] is expected


@pytest.mark.anyio
@pytest.mark.parametrize(("setting", "expected"), _IP_TYPES)
async def test_worker_database_dials_the_configured_ip_type(setting, expected):
    mock_connector = MagicMock()
    mock_connector.connect_async = AsyncMock(return_value="cloud_conn")
    mock_connector.close_async = AsyncMock()
    with (
        patch.object(config_service, "USE_CLOUD_SQL_AUTH_PROXY", False),
        patch.object(config_service, "INSTANCE_CONNECTION_NAME", "p:r:i"),
        patch.object(config_service, "DB_IP_TYPE", setting),
        patch("src.database.Connector", return_value=mock_connector),
        patch(
            "src.database.create_async_engine", return_value=AsyncMock()
        ) as mock_create_engine,
    ):
        async with WorkerDatabase():
            creator = mock_create_engine.call_args.kwargs["async_creator"]
            await creator()

    assert mock_connector.connect_async.call_args.kwargs["ip_type"] is expected


@pytest.mark.anyio
@pytest.mark.parametrize(("setting", "expected"), _IP_TYPES)
async def test_alembic_connection_dials_the_configured_ip_type(
    setting, expected
):
    """alembic/env.py is a script that runs its migrations on import, so load
    it in offline mode against a stand-in alembic context and call the
    connection helper it defines.
    """
    env_path = Path(__file__).parents[1] / "alembic" / "env.py"
    fake_context = MagicMock()
    fake_context.is_offline_mode.return_value = True
    fake_context.config.config_file_name = None
    mock_connector = MagicMock()
    mock_connector.connect_async = AsyncMock(return_value="cloud_conn")

    with (
        patch.object(alembic, "context", fake_context),
        patch.dict(os.environ),
        patch.object(config_service, "INSTANCE_CONNECTION_NAME", "p:r:i"),
        patch.object(config_service, "DB_IP_TYPE", setting),
    ):
        spec = importlib.util.spec_from_file_location("alembic_env", env_path)
        env = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(env)
        with patch.object(env, "Connector", return_value=mock_connector):
            await env.alembic_get_connection()

    assert mock_connector.connect_async.call_args.kwargs["ip_type"] is expected
