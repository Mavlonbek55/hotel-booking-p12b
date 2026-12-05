# What a promise costs (P12b Step 4)

Run the benchmark from the project folder while all three PostgreSQL services are healthy:

```powershell
python tools/commit_cost.py
```

The tool warms up each path 20 times, then measures 200 runs each. It alternates the paths so both experience similar laptop load. It uses scratch tables (`cost_bookings`, `cost_decisions`, `cost_payments`) and drops them after the run; it does not write to the hotel reservations or guest accounts.

Record the actual output from your machine here:

| Path | Median | 95th percentile |
|---|---:|---:|
| One after the other | _run benchmark_ | _run benchmark_ |
| Two-phase commit | _run benchmark_ | _run benchmark_ |

**Measured extra median cost:** _two-phase median minus sequential median_ ms.

## Why 2PC costs more

- The sequential path performs two writes/commits, one in each database.
- The 2PC path writes both pieces, prepares both transactions, writes the decision, then commits both prepared transactions. The protocol adds database round trips and durable writes.
- Locks remain held while the coordinator exchanges the prepare and commit messages.
- If the databases are on different machines, network round trips add further latency.

Use your own measured values in ADR-007. Do not copy example timings from another computer.
