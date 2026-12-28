# Upload inbox draft

Apply in order on fresh test databases only. Use 103 for destinations, 104 for the upload inbox, 105 for viewer links, 106 for interaction receipts and 107 for Google identity. Reserve 108 for the proposed analytics index. Earlier draft databases have conflicting history. Never renumber an applied database.

## Proposed retention before activation

Stop retrying after 48 hours from first receipt. Keep completed and expired keys across subscription renewal. Before pruning, enforce a maximum original publication age of 7 days at verification and reject missing or untrusted dates. This prevents old metadata edits from becoming fresh announcements. Keep inbox keys for 30 days past retry expiry, then delete at most 100 eligible rows per hourly maintenance tick using an expiry index. Skip active claims and rows lacking expiry. Alert on backlog or missing expiry. Do not purge the separate Discord send ledger. Never requeue an uncertain POST.

This proposal needs owner review and replay tests at both cutoffs. No cleanup, subscription, listener or retry task is registered.
