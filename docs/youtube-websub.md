# YouTube upload notification staging

This is an offline contract. Nothing registers callbacks, creates tables at startup, enrolls channels, calls Google or sends announcements.

[Google's push guide](https://developers.google.com/youtube/v3/guides/push_notifications) documents Atom notifications for uploads **and title or description updates**. Neither a new feed entry nor an unseen ID proves a new upload. The feed uses the documented self link, Atom and YouTube namespaces. The implementation ignores title, links and author text as untrusted. Tombstones do not enqueue uploads.

## Before enabling a receiver

1. Require an authorized broadcaster opt-in. Generate a distinct random callback capability and secret per subscription, store them securely, and keep a pending intent with expiry. Resolve the callback against that record. Never select a tenant using feed data. Reject duplicate query keys and signature headers. For [WebSub verification](https://www.w3.org/TR/websub/#hub-verifies-intent), match the pending mode and exact topic, return only the challenge as plain text, consume the intent atomically and persist the granted lease. Renew before expiry without resetting the initial opt-in time. Invalidate old callbacks on disconnect or channel change.
2. Confirm actual hub topic spelling and [authenticated distribution](https://www.w3.org/TR/websub/#authenticated-content-distribution) support in a controlled environment. The offline parser requires HMAC-SHA256 over original bytes with a 32–199 byte secret. The Google guide does not guarantee that algorithm. Keep enrollment disabled if incompatible. Require HTTPS, bound the request while reading to 256 KiB, reject compressed bodies and unexpected media types, and rate limit before parsing. UTF-8 only, at most 100 entries, 3,000 elements and 16 levels. These are local limits. No partial acceptance on invalid entries.
3. Migration 104 preserves the inbox schema. No receiver or retry worker is registered. Review consent, replay protection, quota and retention before activation.
