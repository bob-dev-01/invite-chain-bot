import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

os.environ.update(
    AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test", AWS_DEFAULT_REGION="ap-south-1"
)
os.environ.pop("AWS_PROFILE", None)

import boto3
import pytest
import yaml
from moto import mock_aws

from config import Settings
from models import User
from repositories.dynamodb import DynamoRepository
from services.invite_service import InviteService
from services.notifier import Delivery

ADMIN = 1
PREFIX = "test"
TEMPLATE = Path(__file__).parents[1] / "infra" / "template.yaml"


class _TemplateLoader(yaml.SafeLoader):
    pass


_TemplateLoader.add_multi_constructor(
    "!",
    lambda loader, tag, node: (
        loader.construct_scalar(node)
        if isinstance(node, yaml.ScalarNode)
        else loader.construct_sequence(node)
    ),
)


def _create_tables(client) -> None:
    """Create the tables described in the real template, so the tests check its schema too."""
    template = yaml.load(TEMPLATE.read_text("utf-8"), _TemplateLoader)  # noqa: S506
    keep = ("AttributeDefinitions", "KeySchema", "GlobalSecondaryIndexes", "ProvisionedThroughput")
    for resource in template["Resources"].values():
        if resource["Type"] == "AWS::DynamoDB::Table":
            properties = resource["Properties"]
            client.create_table(
                TableName=properties["TableName"].replace("${AWS::StackName}", PREFIX),
                **{key: properties[key] for key in keep if key in properties},
            )


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2027, 1, 1, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(milliseconds=1)  # real calls never share a timestamp
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []
        self.results: dict[int, Delivery] = {}

    async def send(self, user_id, text, keyboard=None) -> Delivery:
        self.sent.append((user_id, text))
        return self.results.get(user_id, Delivery.OK)

    def to(self, user_id: int) -> list[str]:
        return [text for target, text in self.sent if target == user_id]


@pytest.fixture(scope="session")
def dynamodb():
    """Creating a client is slow, so all tests share one; tables are recreated for each test."""
    with mock_aws():
        yield boto3.client("dynamodb")


@pytest.fixture
def repo(dynamodb):
    for table in dynamodb.list_tables()["TableNames"]:
        dynamodb.delete_table(TableName=table)
    _create_tables(dynamodb)
    return DynamoRepository(dynamodb, PREFIX)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def notifier():
    return FakeNotifier()


@pytest.fixture
def service(repo, notifier, clock):
    return InviteService(repo, notifier, Settings(admin_ids=frozenset({ADMIN})), clock)


@pytest.fixture
def world(service):
    return World(service)


class World:
    """Short helpers for arranging scenarios."""

    def __init__(self, service: InviteService) -> None:
        self.service = service
        self._update_id = 1000

    def join(self, *user_ids: int) -> None:
        for user_id in user_ids:
            self.service.touch(user_id, f"User{user_id}", f"Name {user_id}")

    def user(self, user_id: int) -> User:
        user = self.service.repo.get_user(user_id)
        assert user is not None
        return user

    def code(self, value: str):
        return self.service.repo.get_code(value)

    async def give(self, user_id: int, *codes: str):
        self._update_id += 1
        return await self.service.submit_codes(user_id, codes, self._update_id)

    async def debtor(self, user_id: int, code: str) -> None:
        self.join(user_id)
        await self.give(ADMIN, code)
        await self.service.request_code(user_id)
        assert self.user(user_id).claimed_code_id == code
