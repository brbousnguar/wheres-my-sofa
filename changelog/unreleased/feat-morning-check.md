### Added
- The morning check, a back-office job on the same System API: find the open made-to-order orders that will miss the date promised to the customer, and create a call task for each store's advisor. `scripts/morning_check.py` runs it tool by tool or in Code Mode (the model writes a program that a Deno sandbox runs against the MCP tools), scores each run against an answer key and counts tokens, cost and the customer contacts the model read
- `demo/morning.py`: a page that runs both modes side by side, live, next to the call tasks in the CRM
- `sofa-backoffice-mcp`, a third Mule app: five MCP tools over the System API's back office (open orders, order files, supplier orders, cases, call tasks)
- System API 1.1.2: back-office routes under `/api/backoffice` with their own key, a 147-order book made by `scripts/gen-orderbook.py`, and call tasks in their own object store, one key per order
- README: the morning check's rules, how to run it, and the results of 15 runs on CloudHub 2.0

### Changed
- `deploy-apps.sh` deploys the three apps (`APPS` picks some) and defaults to Mule 4.13.2: CloudHub 2.0 creates a new app only on the newest runtime it offers
