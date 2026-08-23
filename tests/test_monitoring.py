from types import SimpleNamespace

from src.meilisearch_mcp.monitoring import MonitoringManager


class FakeIndex:
    def __init__(self, uid):
        self.uid = uid

    def get_stats(self):
        return {"numberOfDocuments": 3, "isIndexing": False}


class FakeClient:
    def __init__(self, indexes):
        self.indexes = indexes
        self.requested_uids = []

    def get_all_stats(self):
        return {"databaseSize": 42, "lastUpdate": "2026-08-10T00:00:00Z"}

    def get_indexes(self):
        return self.indexes

    def index(self, uid):
        self.requested_uids.append(uid)
        return FakeIndex(uid)


def test_health_status_accepts_sdk_mapping_response_without_iterating_keys():
    client = FakeClient(
        {"results": [{"uid": "messages"}], "offset": 0, "limit": 20, "total": 1}
    )

    result = MonitoringManager(client).get_health_status()

    assert result.indexes_count == 1
    assert result.indexes_info == [
        {"uid": "messages", "documents_count": 3, "is_indexing": False}
    ]
    assert client.requested_uids == ["messages"]


def test_health_status_accepts_object_index_response():
    client = FakeClient([SimpleNamespace(uid="conversations")])

    result = MonitoringManager(client).get_health_status()

    assert result.indexes_info[0]["uid"] == "conversations"


def test_health_status_accepts_direct_uid_string_response():
    client = FakeClient("messages")

    result = MonitoringManager(client).get_health_status()

    assert result.indexes_count == 1
    assert result.indexes_info[0]["uid"] == "messages"
    assert client.requested_uids == ["messages"]


def test_health_status_rejects_non_iterable_index_response():
    client = FakeClient(42)

    try:
        MonitoringManager(client).get_health_status()
    except Exception as exc:
        assert (
            str(exc)
            == "Failed to get health status: Meilisearch indexes response is not iterable"
        )
    else:
        raise AssertionError("malformed index response unexpectedly succeeded")
