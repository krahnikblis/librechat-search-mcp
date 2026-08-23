from typing import Dict, Any, List, Optional
from meilisearch import Client
from dataclasses import dataclass
from datetime import datetime
import json


@dataclass
class HealthStatus:
    """Detailed health status information"""

    is_healthy: bool
    database_size: int
    last_update: datetime
    indexes_count: int
    indexes_info: List[Dict[str, Any]]


@dataclass
class IndexMetrics:
    """Detailed index metrics"""

    number_of_documents: int
    field_distribution: Dict[str, int]
    is_indexing: bool
    index_size: Optional[int] = None


class MonitoringManager:
    """Enhanced monitoring and statistics for Meilisearch"""

    def __init__(self, client: Client):
        self.client = client

    @staticmethod
    def _index_entries(indexes: Any) -> List[Any]:
        """Return index entries from either SDK response shape.

        Older meilisearch-python releases returned a mapping with a
        ``results`` member while newer callers may provide the results list
        directly. Iterating the mapping itself yields strings (``results``,
        ``offset``...), which caused the ``'str' object has no attribute
        'uid'`` diagnostic failure.
        """
        if isinstance(indexes, dict):
            indexes = indexes.get("results", [])
        elif hasattr(indexes, "results"):
            indexes = indexes.results
        # Some SDK adapters expose a single UID directly. Do not pass strings
        # to list(), which would silently turn one UID into one entry per
        # character and produce misleading diagnostics.
        if isinstance(indexes, str):
            return [indexes]
        try:
            return list(indexes or [])
        except TypeError as exc:
            raise ValueError("Meilisearch indexes response is not iterable") from exc

    @staticmethod
    def _index_uid(index: Any) -> str:
        if isinstance(index, dict):
            uid = index.get("uid")
        else:
            uid = getattr(index, "uid", index)
        if not isinstance(uid, str) or not uid:
            raise ValueError("Meilisearch index entry has no valid uid")
        return uid

    def get_health_status(self) -> HealthStatus:
        """Get comprehensive health status"""
        try:
            # Get various stats to build health picture
            stats = self.client.get_all_stats()
            indexes = self._index_entries(self.client.get_indexes())

            indexes_info = []
            for index in indexes:
                index_uid = self._index_uid(index)
                index_stats = self.client.index(index_uid).get_stats()
                indexes_info.append(
                    {
                        "uid": index_uid,
                        "documents_count": index_stats["numberOfDocuments"],
                        "is_indexing": index_stats["isIndexing"],
                    }
                )

            return HealthStatus(
                is_healthy=True,
                database_size=stats["databaseSize"],
                last_update=datetime.fromisoformat(
                    stats["lastUpdate"].replace("Z", "+00:00")
                ),
                indexes_count=len(indexes),
                indexes_info=indexes_info,
            )
        except Exception as e:
            raise Exception(f"Failed to get health status: {str(e)}")

    def get_index_metrics(self, index_uid: str) -> IndexMetrics:
        """Get detailed metrics for an index"""
        try:
            index = self.client.index(index_uid)
            stats = index.get_stats()

            return IndexMetrics(
                number_of_documents=stats["numberOfDocuments"],
                field_distribution=stats["fieldDistribution"],
                is_indexing=stats["isIndexing"],
                index_size=stats.get("indexSize"),
            )
        except Exception as e:
            raise Exception(f"Failed to get index metrics: {str(e)}")

    def get_system_information(self) -> Dict[str, Any]:
        """Get system-level information"""
        try:
            version = self.client.get_version()
            stats = self.client.get_all_stats()

            return {
                "version": version,
                "database_size": stats["databaseSize"],
                "last_update": stats["lastUpdate"],
                "indexes": stats["indexes"],
            }
        except Exception as e:
            raise Exception(f"Failed to get system information: {str(e)}")
