#!/usr/bin/env python3
"""
Kafka -> MongoDB streaming consumer.

Features:
 - Consumes JSON messages from Kafka topics (can pass comma-separated list in KAFKA_TOPICS)
 - Parses and normalizes news items
 - Concurrently inserts/upserts into MongoDB using a ThreadPoolExecutor
 - Creates indexes:
     * unique index on "url"
     * index on "symbol"
     * TTL index on "published_at" (expireAfterSeconds = 30 days)
 - Also runs a periodic cleanup (safety) that deletes news older than 30 days
 - Graceful shutdown on KeyboardInterrupt/SIGTERM
"""

import os
import json
import time
import signal
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Event, Thread

from confluent_kafka import Consumer, KafkaError, KafkaException
from pymongo import MongoClient, ASCENDING, errors

# -------- Configuration via environment variables --------
BOOTSTRAP_SERVERS = os.getenv("BOOTSTRAP_SERVERS", "localhost:9092")
KAFKA_TOPICS = os.getenv("KAFKA_TOPICS", "news-stocks").split(",")  # comma-separated
CONSUMER_GROUP = os.getenv("CONSUMER_GROUP", "news-to-mongo-consumer-group")
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "10"))
MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB", "market_news")
MONGO_COLLECTION = os.getenv("MONGO_COLLECTION", "news")
BATCH_UPSERT = int(os.getenv("BATCH_UPSERT", "1"))  # 1 means immediate per message; >1 for small batches
CLEANUP_INTERVAL_SECONDS = int(os.getenv("CLEANUP_INTERVAL_SECONDS", str(6 * 3600)))  # default every 6 hours
TTL_DAYS = int(os.getenv("TTL_DAYS", "30"))  # documents older than TTL_DAYS will be removed
POLL_TIMEOUT = float(os.getenv("POLL_TIMEOUT", "1.0"))  # seconds to poll kafka

# -------- Derived values --------
TTL_SECONDS = TTL_DAYS * 24 * 3600

print("=" * 80)
print("KAFKA -> MONGODB STREAMING CONSUMER")
print(f"Kafka bootstrap: {BOOTSTRAP_SERVERS}")
print(f"Topics: {KAFKA_TOPICS}")
print(f"Consumer group: {CONSUMER_GROUP}")
print(f"MongoDB URI: {MONGO_URI}")
print(f"MongoDB DB/Collection: {MONGO_DB}/{MONGO_COLLECTION}")
print(f"Concurrency (max workers): {MAX_WORKERS}")
print(f"TTL (days): {TTL_DAYS} ({TTL_SECONDS} seconds)")
print("=" * 80)

# -------- Setup MongoDB client & indexes --------
mongo_client = MongoClient(MONGO_URI)
db = mongo_client[MONGO_DB]
collection = db[MONGO_COLLECTION]

# Create indexes (idempotent)
try:
    # Unique index on URL to avoid duplicate ingestion (if URL is present)
    collection.create_index([("url", ASCENDING)], unique=True, name="uniq_url", background=True, sparse=True)

    # Index on symbol for queries
    collection.create_index([("symbol", ASCENDING)], name="idx_symbol", background=True)

    # TTL index on published_at to auto-expire docs older than TTL_SECONDS
    # NOTE: TTL works on the field value; document will be removed when published_at < (now - expireAfterSeconds).
    collection.create_index([("published_at", ASCENDING)], expireAfterSeconds=TTL_SECONDS, name="ttl_published_at", background=True)
    print("MongoDB indexes ensured (url unique, symbol, TTL on published_at).")
except errors.PyMongoError as e:
    print(f"Error creating MongoDB indexes: {e}")
    raise

# -------- Helper functions --------
def parse_published_at(ts_str):
    """Try to convert published_at string to a Python datetime (UTC-aware naive).
    Supports ISO formats; falls back to current UTC time if parsing fails.
    """
    if not ts_str:
        return datetime.utcnow()
    try:
        # Attempt fromisoformat (handles 'YYYY-MM-DDTHH:MM:SS[.ffffff][+HH:MM]')
        # Python's fromisoformat doesn't accept 'Z', so replace if present.
        s = ts_str.strip()
        if s.endswith("Z"):
            s = s[:-1]  # remove trailing Z (assume UTC)
        # Replace timezone separator if necessary (fromisoformat supports ±HH:MM)
        dt = datetime.fromisoformat(s)
        # If dt is naive, treat as UTC
        if dt.tzinfo is not None:
            # cast to naive UTC
            dt = dt.astimezone(tz=None).replace(tzinfo=None)
        return dt
    except Exception:
        # Try a few common patterns
        fmts = [
            "%Y-%m-%dT%H:%M:%S.%f",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d"
        ]
        for fmt in fmts:
            try:
                return datetime.strptime(ts_str, fmt)
            except Exception:
                continue
    # Last resort: return now UTC
    return datetime.utcnow()

def normalize_message(payload):
    """Return a dict ready to insert into MongoDB.
    payload is expected to be a Python dict (from loaded JSON).
    """
    # Defensive: take values or defaults
    symbol = payload.get("symbol") or "UNKNOWN"
    title = payload.get("title") or ""
    description = payload.get("description") or ""
    url = payload.get("url")
    published_raw = payload.get("published_at") or payload.get("publishedAt") or payload.get("published") or None
    published_at = parse_published_at(published_raw)
    source = payload.get("source") or ""
    category = payload.get("category") or ""

    # Document to insert
    doc = {
        "symbol": symbol,
        "title": title,
        "description": description,
        "url": url,
        "published_at": published_at,   # stored as BSON datetime
        "source": source,
        "category": category,
        "sentiment": None,              # <-- newly added field, defaults to null in MongoDB
        "ingested_at": datetime.utcnow()
    }
    return doc


def upsert_news(doc):
    """Upsert single news doc into MongoDB.
    Uses URL for deduplication when present, otherwise uses combination of (symbol,title,published_at).
    """
    try:
        query = {}
        if doc.get("url"):
            query = {"url": doc["url"]}
            # setOnInsert for fields we don't want to overwrite on duplicate
            update = {"$set": {k: v for k, v in doc.items() if k != "url"}}
            # Use upsert so duplicates are ignored/updated
            result = collection.update_one(query, {"$setOnInsert": doc, "$set": {"ingested_at": doc["ingested_at"]}}, upsert=True)
            # if matched_count > 0 then duplicate existed (no insert)
            return {"status": "upserted" if result.upserted_id else "exists"}
        else:
            # No URL — use symbol+title+published_at to avoid exact duplicates
            query = {"symbol": doc["symbol"], "title": doc["title"], "published_at": doc["published_at"]}
            result = collection.update_one(query, {"$setOnInsert": doc}, upsert=True)
            return {"status": "upserted" if result.upserted_id else "exists"}
    except errors.DuplicateKeyError:
        return {"status": "duplicate_key_error"}
    except Exception as e:
        return {"status": "error", "error": str(e)}

# -------- Periodic cleanup thread (safety) --------
shutdown_event = Event()

def periodic_cleanup():
    """Periodically delete documents older than TTL_DAYS as a safety net."""
    while not shutdown_event.is_set():
        try:
            threshold = datetime.utcnow() - timedelta(days=TTL_DAYS)
            res = collection.delete_many({"published_at": {"$lt": threshold}})
            if res.deleted_count:
                print(f"[cleanup] Deleted {res.deleted_count} old documents older than {TTL_DAYS} days.")
            else:
                print("[cleanup] No old documents to delete.")
        except Exception as e:
            print(f"[cleanup] Error during cleanup: {e}")
        # Sleep until next run or until shutdown
        shutdown_event.wait(CLEANUP_INTERVAL_SECONDS)

# Start cleanup thread
cleanup_thread = Thread(target=periodic_cleanup, daemon=True)
cleanup_thread.start()

# -------- Kafka consumer setup --------
consumer_conf = {
    "bootstrap.servers": BOOTSTRAP_SERVERS,
    "group.id": CONSUMER_GROUP,
    "auto.offset.reset": "earliest",
    "enable.auto.commit": True,
    "session.timeout.ms": 60000,
    # any other rdkafka/confluent config can be added via env
}

consumer = Consumer(consumer_conf)
consumer.subscribe([t.strip() for t in KAFKA_TOPICS if t.strip()])

# Thread pool for concurrently processing messages
executor = ThreadPoolExecutor(max_workers=MAX_WORKERS)

print("Starting Kafka consumer loop. Press Ctrl+C to stop.")

# Graceful shutdown handler
def handle_shutdown(signum, frame):
    print(f"Received signal {signum}. Shutting down...")
    shutdown_event.set()

signal.signal(signal.SIGINT, handle_shutdown)
signal.signal(signal.SIGTERM, handle_shutdown)

try:
    futures = []
    while not shutdown_event.is_set():
        try:
            msg = consumer.poll(POLL_TIMEOUT)
        except KafkaException as e:
            print(f"Kafka poll error: {e}")
            continue

        if msg is None:
            # no message this poll interval
            continue

        if msg.error():
            # handle error types (EOF etc.)
            # For real cluster, treat errors appropriately
            if msg.error().code() == KafkaError._PARTITION_EOF:
                # Reached end of partition, continue
                continue
            else:
                print(f"Kafka error: {msg.error()}")
                continue

        # Got a valid message
        try:
            raw = msg.value().decode("utf-8") if isinstance(msg.value(), (bytes, bytearray)) else msg.value()
            payload = json.loads(raw)
        except Exception as e:
            print(f"Failed to decode/parse message: {e}. Raw payload: {msg.value()}")
            continue

        # Submit to thread pool to insert into Mongo
        # We submit a small wrapper to catch errors and log them
        def task_insert(item_payload):
            try:
                doc = normalize_message(item_payload)
                result = upsert_news(doc)
                return result
            except Exception as e:
                return {"status": "error", "error": str(e)}

        future = executor.submit(task_insert, payload)
        futures.append(future)

        # Optionally keep limited futures list to avoid memory growth
        # Cleanup finished futures
        if len(futures) > (MAX_WORKERS * 10):
            new_futures = []
            for f in futures:
                if f.done():
                    try:
                        r = f.result()
                        # small log for failures
                        if r.get("status") not in ("upserted", "exists"):
                            print(f"[worker] Insert result: {r}")
                    except Exception as e:
                        print(f"[worker] Future raised: {e}")
                else:
                    new_futures.append(f)
            futures = new_futures

    # end main loop
except KeyboardInterrupt:
    print("KeyboardInterrupt received. Shutting down consumer loop.")
finally:
    # Wait for pending futures to finish (briefly)
    print("Waiting for worker tasks to finish...")
    executor.shutdown(wait=True, timeout=30)
    try:
        consumer.close()
    except Exception:
        pass
    # Stop cleanup thread
    shutdown_event.set()
    cleanup_thread.join(timeout=5)
    mongo_client.close()
    print("Shutdown complete.")
""" aAUMV VCYAS  DST NT56 """