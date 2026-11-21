"""Data platform bus library (docs/DATA_PLATFORM.md): envelope v1, schemas, publisher,
consumer base, row builders and tools. Collectors publish once to NATS JetStream; sinks
(QuestDB writer, Fabric shipper, Eventstream forwarder) consume with their own cursors."""
ENVELOPE_VERSION = 1
