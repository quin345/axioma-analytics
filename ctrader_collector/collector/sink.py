import json
import logging

from azure.eventhub import EventData, EventHubProducerClient
from azure.identity import DefaultAzureCredential

log = logging.getLogger(__name__)

MAX_BUFFERED = 100   # flush as soon as this many records are waiting


class EventHubSink:
    """
    Buffers records and sends them in batches. One partition key per stream keeps
    a stream's events in order. The caller must call flush() at least every
    ~250 ms (main.py does) to bound latency. Errors are raised, never swallowed.
    """

    def __init__(self, namespace, hub_name, producer=None, max_buffered=MAX_BUFFERED):
        self._producer = producer or EventHubProducerClient(
            fully_qualified_namespace=namespace,
            eventhub_name=hub_name,
            credential=DefaultAzureCredential(),
        )
        self._max_buffered = max_buffered
        self._pending = {}   # partition key -> list of JSON strings
        self._count = 0

    def send(self, record, partition_key):
        """Queue one dict; flushes if the buffer is full."""
        self._pending.setdefault(partition_key, []).append(json.dumps(record))
        self._count += 1
        if self._count >= self._max_buffered:
            self.flush()

    def flush(self):
        """Send everything queued. A key is dropped from the buffer only once sent."""
        for key in list(self._pending):
            self._send_key(key, self._pending[key])
            self._count -= len(self._pending.pop(key))

    def _send_key(self, key, bodies):
        batch = self._producer.create_batch(partition_key=key)
        in_batch = 0
        for body in bodies:
            try:
                batch.add(EventData(body))
            except ValueError:
                # Batch is full: send it and start a new one. A single record
                # that does not fit in an empty batch is a real error.
                if in_batch == 0:
                    raise
                self._producer.send_batch(batch)
                batch = self._producer.create_batch(partition_key=key)
                batch.add(EventData(body))
                in_batch = 0
            in_batch += 1
        if in_batch:
            self._producer.send_batch(batch)

    def close(self):
        try:
            self.flush()
        finally:
            self._producer.close()
