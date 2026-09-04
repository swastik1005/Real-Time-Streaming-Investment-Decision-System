#!/usr/bin/env python3
import os
import json
import time
import random
import requests
from confluent_kafka import Producer

KAFKA_BOOTSTRAP_SERVERS = os.getenv("BOOTSTRAP_SERVERS", "localhost:9092")
KAFKA_TOPIC = os.getenv("TOPIC_NAME", "market-data")
POLL_INTERVAL = int(os.getenv("POLL_INTERVAL", 10))

COINS = {
    "BTC": "bitcoin",
    "ETH": "ethereum", 
    "LTC": "litecoin"
}

COINGECKO_URL = "https://api.coingecko.com/api/v3/simple/price"

def create_producer():
    conf = {
        'bootstrap.servers': KAFKA_BOOTSTRAP_SERVERS,
        'client.id': 'crypto-price-producer'
    }
    return Producer(conf)

def fetch_all_coin_prices():
    """Fetch prices for all coins in a single API call"""
    try:
        coin_ids = ",".join(COINS.values())
        
        params = {
            'ids': coin_ids,
            'vs_currencies': 'usd',
            'include_24hr_vol': 'true',
            'include_24hr_change': 'true'
        }
        
        resp = requests.get(COINGECKO_URL, params=params, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        
        results = []
        timestamp = int(time.time() * 1000)
        
        for symbol, coin_id in COINS.items():
            if coin_id in data:
                coin_data = data[coin_id]
                price = coin_data.get('usd', 0)
                volume_24h = coin_data.get('usd_24h_vol', 0)
                
                spread_pct = random.uniform(0.0005, 0.0015)
                spread = price * spread_pct
                bid = round(price - spread/2, 2)
                ask = round(price + spread/2, 2)
                
                volume = int(volume_24h) if volume_24h else random.randint(1000, 50000)
                
                results.append({
                    "timestamp": timestamp,
                    "symbol": symbol,
                    "price": round(price, 2),
                    "volume": volume,
                    "bid": bid,
                    "ask": ask
                })
        
        return results
        
    except requests.exceptions.RequestException as e:
        print(f"API request error: {e}")
        return []
    except Exception as e:
        print(f"Error processing data: {e}")
        return []

def delivery_report(err, msg):
    if err:
        print(f"Delivery failed: {err}")
    else:
        print(f"Message delivered to {msg.topic()} [{msg.partition()}] @ {msg.offset()}")

def main():
    producer = create_producer()
    print("Starting Crypto Price Producer")
    print(f"Bootstrap servers: {KAFKA_BOOTSTRAP_SERVERS}")
    print(f"Topic: {KAFKA_TOPIC}")
    print(f"Coins: {', '.join(COINS.keys())}")
    print(f"Poll interval: {POLL_INTERVAL}s")
    print(f"API: CoinGecko")
    print("Press Ctrl+C to stop\n")

    try:
        while True:
            coin_data = fetch_all_coin_prices()
            
            if coin_data:
                for data in coin_data:
                    print(f"{data['symbol']}: ${data['price']:,.2f} "
                          f"(bid: ${data['bid']:,.2f}, ask: ${data['ask']:,.2f}, "
                          f"vol: {data['volume']:,})")
                    
                    producer.produce(
                        KAFKA_TOPIC,
                        key=data['symbol'].encode('utf-8'),
                        value=json.dumps(data).encode('utf-8'),
                        callback=delivery_report
                    )
                    producer.poll(0)
                
                producer.flush()
                print("Batch sent successfully\n")
            else:
                print("No data fetched this cycle\n")
            
            time.sleep(POLL_INTERVAL)
            
    except KeyboardInterrupt:
        print("\nStopping producer...")
        producer.flush()
        print("Producer stopped cleanly")

if __name__ == "__main__":
    main()