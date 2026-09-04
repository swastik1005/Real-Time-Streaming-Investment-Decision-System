import pathway as pw
import os
from schemas import MarketDataSchema

BOOTSTRAP_SERVERS = os.getenv("BOOTSTRAP_SERVERS", "kafka-broker:9092")
TOPIC = os.getenv("TOPIC_NAME", "market-data")
OUTPUT_DIR = os.getenv("OUTPUT_DIR", "/app/output")

os.makedirs(OUTPUT_DIR, exist_ok=True)


print(f" Starting Pathway consumer...")
print(f" Bootstrap servers: {BOOTSTRAP_SERVERS}")
print(f" Topic: {TOPIC}")
print(f" Output directory: {OUTPUT_DIR}\n")

# Read from Kafka
stream = pw.io.kafka.read(
    rdkafka_settings={
        "bootstrap.servers": BOOTSTRAP_SERVERS,
        "group.id": "pathway-consumer-group",
        "auto.offset.reset": "earliest",
    },
    topic=TOPIC,
    format="json",
    schema=MarketDataSchema,
    autocommit_duration_ms=1000
)

# Add calculated fields
enriched_stream = stream.select(
    *pw.this,
    spread=pw.this.ask - pw.this.bid,
    mid_price=(pw.this.ask + pw.this.bid) / 2
)

# Write enriched data to CSV
pw.io.csv.write(enriched_stream, f"{OUTPUT_DIR}/market_data.csv")

# Calculate statistics by symbol
symbol_stats = enriched_stream.groupby(pw.this.symbol).reduce(
    symbol=pw.this.symbol,
    count=pw.reducers.count(),
    avg_price=pw.reducers.avg(pw.this.price),
    max_price=pw.reducers.max(pw.this.price),
    min_price=pw.reducers.min(pw.this.price),
    total_volume=pw.reducers.sum(pw.this.volume),
)

# Write statistics to separate CSV
pw.io.csv.write(symbol_stats, f"{OUTPUT_DIR}/symbol_stats.csv")

print("✓ Pipeline configured. Starting processing...")
pw.run()