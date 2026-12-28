"""DynamoDB implementation of the storage interface."""

import random
import time
from collections import Counter
from collections.abc import Iterator
from typing import Any

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

from models import Available, Code, CodeLength, User, UserStatus, Waiting
from repositories.base import Changes, Conflict

WAITING = "WAITING"
AVAILABLE = "AVAILABLE"
CODE_LENGTH_KEY = "config#code_length"
ADMINS_KEY = "config#admins"

_CONFLICT_REASONS = {"ConditionalCheckFailed", "TransactionConflict"}
_THROTTLE_REASONS = {"ThrottlingError", "ProvisionedThroughputExceeded"}
_MAX_THROTTLE_RETRIES = 6

_serializer = TypeSerializer()
_deserializer = TypeDeserializer()


def _pack(item: dict[str, Any]) -> dict[str, Any]:
    return {key: _serializer.serialize(value) for key, value in item.items()}


def _unpack(item: dict[str, Any]) -> dict[str, Any]:
    return {key: _deserializer.deserialize(value) for key, value in item.items()}


class DynamoRepository:
    def __init__(self, client: Any, prefix: str) -> None:
        self._db = client
        self._users = f"{prefix}-users"
        self._codes = f"{prefix}-codes"
        self._queue = f"{prefix}-queue"
        self._state = f"{prefix}-bot-state"

    # --- atomic writes ---

    def commit(self, changes: Changes) -> None:
        writes = [self._versioned_put(self._users, "user_id", user) for user in changes.users]
        writes += [self._versioned_put(self._codes, "code_normalized", c) for c in changes.codes]
        writes += [self._queue_put(WAITING, item) for item in changes.add_waiting]
        writes += [self._queue_put(AVAILABLE, item) for item in changes.add_available]
        writes += [self._queue_delete(WAITING, pos) for pos in changes.remove_waiting]
        writes += [self._queue_delete(AVAILABLE, pos) for pos in changes.remove_available]
        for attempt in range(_MAX_THROTTLE_RETRIES + 1):
            try:
                self._db.transact_write_items(TransactItems=writes)
                return
            except self._db.exceptions.TransactionCanceledException as error:
                reasons = {r.get("Code") for r in error.response.get("CancellationReasons", [])}
                if reasons & _CONFLICT_REASONS:
                    raise Conflict from error
                if not reasons & _THROTTLE_REASONS or attempt == _MAX_THROTTLE_RETRIES:
                    raise
                time.sleep(0.1 * 2**attempt * random.uniform(0.5, 1))  # noqa: S311
            except ClientError as error:
                if error.response["Error"]["Code"] == "TransactionConflictException":
                    raise Conflict from error
                raise

    @staticmethod
    def _versioned_put(table: str, key: str, model: User | Code) -> dict[str, Any]:
        # None is never stored: DynamoDB rejects NULL in index keys.
        item = model.model_dump(mode="json", exclude_none=True) | {"version": model.version + 1}
        put: dict[str, Any] = {"TableName": table, "Item": _pack(item)}
        if model.version == 0:
            put |= {
                "ConditionExpression": "attribute_not_exists(#k)",
                "ExpressionAttributeNames": {"#k": key},
            }
        else:
            put |= {
                "ConditionExpression": "#v = :v",
                "ExpressionAttributeNames": {"#v": "version"},
                "ExpressionAttributeValues": _pack({":v": model.version}),
            }
        return {"Put": put}

    def _queue_put(self, name: str, item: Waiting | Available) -> dict[str, Any]:
        return {
            "Put": {
                "TableName": self._queue,
                "Item": _pack({"queue_name": name} | item.model_dump(mode="json")),
                "ConditionExpression": "attribute_not_exists(#p)",
                "ExpressionAttributeNames": {"#p": "position"},
            }
        }

    def _queue_delete(self, name: str, position: str) -> dict[str, Any]:
        return {
            "Delete": {
                "TableName": self._queue,
                "Key": _pack({"queue_name": name, "position": position}),
                "ConditionExpression": "attribute_exists(#p)",
                "ExpressionAttributeNames": {"#p": "position"},
            }
        }

    # --- reads ---

    def _get(self, table: str, key: dict[str, Any]) -> dict[str, Any] | None:
        item = self._db.get_item(TableName=table, Key=_pack(key), ConsistentRead=True).get("Item")
        return _unpack(item) if item else None

    def _pages(self, operation: str, **kwargs: Any) -> Iterator[dict[str, Any]]:
        yield from self._db.get_paginator(operation).paginate(**kwargs)

    def get_user(self, user_id: int) -> User | None:
        item = self._get(self._users, {"user_id": user_id})
        return User(**item) if item else None

    def get_code(self, code_normalized: str) -> Code | None:
        item = self._get(self._codes, {"code_normalized": code_normalized})
        return Code(**item) if item else None

    def find_users_by_username(self, username: str) -> list[User]:
        found = []
        for page in self._pages(
            "query",
            TableName=self._users,
            IndexName="username-index",
            KeyConditionExpression="username = :u",
            ExpressionAttributeValues=_pack({":u": username}),
        ):
            for item in page["Items"]:
                # The index may lag, so the name is checked against the table itself.
                user = self.get_user(int(_unpack(item)["user_id"]))
                if user and user.username == username:
                    found.append(user)
        return found

    def iter_debtors(self) -> Iterator[User]:
        for page in self._pages(
            "query",
            TableName=self._users,
            IndexName="status-debt_since-index",
            KeyConditionExpression="#s = :s",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues=_pack({":s": UserStatus.DEBTOR.value}),
        ):
            for item in page["Items"]:
                yield User(**_unpack(item))

    def _first_in_queue(self, name: str) -> dict[str, Any] | None:
        items = self._db.query(
            TableName=self._queue,
            KeyConditionExpression="queue_name = :n",
            ExpressionAttributeValues=_pack({":n": name}),
            ConsistentRead=True,
            Limit=1,
        )["Items"]
        return _unpack(items[0]) if items else None

    def first_waiting(self) -> Waiting | None:
        item = self._first_in_queue(WAITING)
        return Waiting(**item) if item else None

    def first_available(self) -> Available | None:
        item = self._first_in_queue(AVAILABLE)
        return Available(**item) if item else None

    def _count_queue(self, name: str, before: str | None = None) -> int:
        query: dict[str, Any] = {
            "KeyConditionExpression": "queue_name = :n",
            "ExpressionAttributeValues": _pack({":n": name}),
        }
        if before is not None:
            query["KeyConditionExpression"] += " AND #p < :p"
            query["ExpressionAttributeNames"] = {"#p": "position"}
            query["ExpressionAttributeValues"] |= _pack({":p": before})
        pages = self._pages(
            "query", TableName=self._queue, Select="COUNT", ConsistentRead=True, **query
        )
        return sum(page["Count"] for page in pages)

    def count_waiting(self, before: str | None = None) -> int:
        return self._count_queue(WAITING, before)

    def count_available(self) -> int:
        return self._count_queue(AVAILABLE)

    def count_users(self) -> dict[UserStatus, int]:
        counts: Counter[UserStatus] = Counter()
        for page in self._pages(
            "scan",
            TableName=self._users,
            ProjectionExpression="#s",
            ExpressionAttributeNames={"#s": "status"},
        ):
            counts.update(UserStatus(_unpack(item)["status"]) for item in page["Items"])
        return dict(counts)

    def iter_codes(self) -> Iterator[Code]:
        for page in self._pages("scan", TableName=self._codes):
            for item in page["Items"]:
                yield Code(**_unpack(item))

    # --- settings (stored without expires_at, so TTL never removes them) ---

    def get_code_length(self) -> CodeLength:
        return CodeLength(**(self._get(self._state, {"key": CODE_LENGTH_KEY}) or {}))

    def set_code_length(self, length: CodeLength) -> None:
        item = {"key": CODE_LENGTH_KEY} | length.model_dump()
        self._db.put_item(TableName=self._state, Item=_pack(item))

    def get_added_admins(self) -> frozenset[int]:
        item = self._get(self._state, {"key": ADMINS_KEY}) or {}
        return frozenset(int(user_id) for user_id in item.get("user_ids", []))

    def change_added_admins(self, add: int | None = None, remove: int | None = None) -> None:
        item = self._get(self._state, {"key": ADMINS_KEY}) or {}
        version = item.get("version", 0)
        current = {int(user_id) for user_id in item.get("user_ids", [])}
        updated = (current | {add}) - {None, remove}
        try:
            self._db.put_item(
                TableName=self._state,
                Item=_pack(
                    {"key": ADMINS_KEY, "user_ids": sorted(updated), "version": version + 1}
                ),
                ConditionExpression="attribute_not_exists(#v) OR #v = :v",
                ExpressionAttributeNames={"#v": "version"},
                ExpressionAttributeValues=_pack({":v": version}),
            )
        except self._db.exceptions.ConditionalCheckFailedException as error:
            raise Conflict from error

    # --- short-lived state ---

    def _put_state(self, key: str, expires_at: int) -> None:
        self._db.put_item(TableName=self._state, Item=_pack({"key": key, "expires_at": expires_at}))

    def is_update_done(self, update_id: int) -> bool:
        return self._get(self._state, {"key": f"update#{update_id}"}) is not None

    def mark_update_done(self, update_id: int, expires_at: int) -> None:
        self._put_state(f"update#{update_id}", expires_at)

    def open_session(self, user_id: int, expires_at: int) -> None:
        self._put_state(f"session#{user_id}", expires_at)

    def has_session(self, user_id: int, now: int) -> bool:
        # TTL deletion is delayed, so the expiry is checked here as well.
        item = self._get(self._state, {"key": f"session#{user_id}"})
        return item is not None and item["expires_at"] > now

    def close_session(self, user_id: int) -> None:
        self._db.delete_item(TableName=self._state, Key=_pack({"key": f"session#{user_id}"}))
