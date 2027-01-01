# Send a HomeVoice announcement

Use a trusted workflow with access to the HTTPS gateway. Store `<PUSH_TOKEN>`
(the gateway API bearer credential) in its secret store. Keep credentials out
of prompts, URLs and logs. Fix the destination and source in the workflow.

```http
POST /v1/devices/<DEVICE_ID>/push HTTP/1.1
Host: gateway.example.invalid
Authorization: Bearer <PUSH_TOKEN>
Content-Type: application/json

{
  "source_agent": "webhook",
  "push_id": "<EVENT_ID>",
  "speak_text": "Your report is ready.",
  "priority": "normal",
  "respect_dnd": true
}
```

URL-encode the device ID as one path segment. Use a stable, nonempty event
key for `push_id`. **Deduplicate before sending.** The gateway echoes the
key and can deliver repeated requests twice. It ignores the
`Idempotency-Key` header. Disable automatic retries on ambiguous timeouts.

- **Coze** — configure an HTTP request step with the headers above. Map the
  triggering event ID and approved announcement into the JSON body.
- **Dify** — use a workflow HTTP Request node with a secret variable for
  bearer auth. Branch on `suppressed_by_dnd` in the JSON response.
- **n8n** — use HTTP Request with a bearer credential and JSON body. Filter
  duplicate upstream event IDs before the request.
- **cron** — provide `GATEWAY_URL=https://gateway.example.invalid`,
  `DEVICE_ID=<DEVICE_ID>` and `PUSH_TOKEN=<PUSH_TOKEN>` in the job's protected
  environment. Run the stdlib client from the repository root with a unique
  key per scheduled occurrence.

```sh
python examples/webhook_push/push_example.py --idempotency-key '<EVENT_ID>' --priority normal 'Your report is ready.'
```

With DND active, low and normal announcements using this payload return
HTTP 200 with `suppressed_by_dnd: true` and `spoken: false`. Treat that as
final. Urgent pushes override DND even with `respect_dnd: true` and always
require an allowlisted source. The script never requests a separate DND
override. A successful send does not confirm audible playback.

Check 401 for bearer auth, 403 for urgent policy, 404 for an offline device
and 409 for a device without proactive push support.
