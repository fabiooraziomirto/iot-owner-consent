# S4T Trust HPC - Notification Module

This module listens to events on the blockchain (Hardhat) and sends notification emails to the owners (simulated role).

## Features
- **Independent Poller**: Connects to the RPC node and checks for new blocks in the background.
- **Idempotence**: Saves the last processed block in the `state/` volume (in `last_processed_block.txt`) so as not to resend notifications on restarts.
- **Mailpit**: Uses Mailpit as a local SMTP server to capture the sent emails without needing to configure external providers or real credentials.

## Startup
It is generally started via docker compose from the `deploy/` root level:

```bash
docker compose up -d
```

## Viewing Emails
The emails can be viewed through the Mailpit web interface, available at:
[http://localhost:8025](http://localhost:8025)

## Tests
To run the unit and integration tests (from this module's directory):
```bash
pytest tests/
```
