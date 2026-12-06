import type { RedisStreamClient } from '../../src/gateway/src/gateway.js';

export class SimulatedRedisStream implements RedisStreamClient {
  public pending = new Map<
    string,
    { consumer: string; payload: string; acked: boolean; deliveries: number }
  >();
  public ackCalls: string[] = [];
  public dlqEntries: Array<{ id: string; fields: string[] }> = [];
  public failNextAck = false;

  public addEntry(msgId: string, consumer: string, rawPayload: string): void {
    this.pending.set(msgId, {
      consumer,
      payload: rawPayload,
      acked: false,
      deliveries: 1,
    });
  }

  public async xautoclaim(
    _stream: string,
    _group: string,
    consumer: string,
    _minIdle: number,
    _start: string,
    _countKw: 'COUNT',
    _count: number,
  ): Promise<unknown> {
    const claimed: Array<[string, string[]]> = [];
    for (const [id, entry] of this.pending.entries()) {
      if (!entry.acked) {
        entry.consumer = consumer;
        entry.deliveries += 1;
        claimed.push([id, ['payload', entry.payload]]);
      }
    }
    return ['0-0', claimed];
  }

  public async xpending(
    _key: string,
    _group: string,
    start: string,
    _end: string,
    _count: number,
  ): Promise<unknown> {
    const entry = this.pending.get(start);
    if (!entry || entry.acked) return [];
    return [[start, entry.consumer, 1000, entry.deliveries]];
  }

  public async xadd(key: string, _id: string, ...args: string[]): Promise<string | null> {
    const id = `${Date.now()}-${this.dlqEntries.length}`;
    if (key.includes('dlq')) {
      this.dlqEntries.push({ id, fields: args });
    }
    return id;
  }

  public async xack(_key: string, _group: string, ...ids: string[]): Promise<number> {
    if (this.failNextAck) {
      this.failNextAck = false;
      throw new Error('SIMULATED_CONSUMER_CRASH_BEFORE_XACK');
    }
    let count = 0;
    for (const id of ids) {
      const entry = this.pending.get(id);
      if (entry && !entry.acked) {
        entry.acked = true;
        this.ackCalls.push(id);
        count += 1;
      }
    }
    return count;
  }
}
