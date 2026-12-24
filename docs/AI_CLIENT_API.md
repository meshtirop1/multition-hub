# Calling an AI release from your program

For developers of clients. Send the declared input, get the declared output. Two addresses, JSON only, HTTPS only.

**These addresses are for tests.** The only model that answers puts the rows of a small table in order by a fixed formula. It is not medical, it learned from nothing, and nobody may base a decision on it. No price is charged. The addresses are switched off until Multition opens them, and then answer 404 to everybody.

Medical models and FHIR reports are at `/api/v1/deployments/`. See [CLINICAL_AI_DISTRIBUTION_AND_LICENSING.md](CLINICAL_AI_DISTRIBUTION_AND_LICENSING.md).

## What you need

- A test key. It starts with `mht_test_` and is shown once. Keep it on your server, never in an app or a web page.
- A contract that names the exact model and version, for example `TEST-TABLE-1@1.0`, its days, and how many calls you have in each month. Multition sets both up.

## Never send personal data

- **Never put personal data in the request number** (`Idempotency-Key`). No name, patient or insurance number, date of birth, phone number or email address, also not in part or as a hash. The request number is stored as you send it and is not deleted after some hours. Use a random UUID.
- Send only the declared fields. Anything else is refused. The input is not stored and not logged. We keep a keyed mark of it, which only tells us whether a repeated input is the same.
- The answer is stored encrypted for some hours, so that you can ask for it again, and is then deleted.

## Send a call

```
POST /api/v1/ai/run
```

| Header | |
| --- | --- |
| `Authorization: Bearer mht_test_...` | Your key. `X-Multition-Key` works too |
| `Content-Type: application/json` | Needed |
| `Idempotency-Key` | The request number, a new one for each new call. 1 to 64 letters, digits, `.`, `_` and `-` |

```bash
curl https://YOUR-MULTITION-ADDRESS/api/v1/ai/run \
  -H "Authorization: Bearer $MULTITION_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: 6f1c0a52-8d0e-4a35-9a55-0d9c4f0c7a11" \
  -d '{"model": "TEST-TABLE-1@1.0", "input": {"rows": [{"first": 10, "second": 0}, {"first": 100, "second": 100}]}}'
```

```json
{
  "call_id": "0b0f7b1e-5a0c-4c43-9d3e-6a3f6f0f2c55",
  "model": "TEST-TABLE-1@1.0",
  "state": "succeeded",
  "is_test": true,
  "accepted_at": "2027-01-11T08:15:02.123456+00:00",
  "repeated": false,
  "answer": {"order": [{"position": 2, "score": 7.0}, {"position": 1, "score": 100.0}]},
  "notice": "TEST ONLY. A fixed formula puts rows in order. No trained model, not medical, not for any decision.",
  "model_is_stopped": false
}
```

Show `notice` wherever you show the answer. Numbers are rounded to about 7 digits.

The input of the test model is one table `rows` of 1 to 100 rows. Each row has `first` and `second`, numbers from 0 to 100. The output `order` has one row for each row that you sent, in the same order.

## Send it again

When the connection breaks, or you get a 5xx, send **the same call with the same request number**. A call never counts twice this way.

| What happened to the first call | What you get |
| --- | --- |
| It was answered | 200, the same answer, `"repeated": true`. It does not count again |
| It is still running | 202 with `Retry-After`. Send it again, or read it |
| It failed on our side | It runs again |
| It was refused with 400, 403, 404, 413, 415, 422 `input_refused`, 429 or 503 `busy` | The number is still free |
| It was answered, but the answer is deleted | 410 `answer_deleted`. It does not count again and does not run again. Take a new number for a new answer |

The same number with another input or another model gives 422 `request_number_used`. Wait a little longer before each new try, and stop after a few.

## Read a call

```
GET /api/v1/ai/calls/<call_id>
```

It gives the same body as above with `"repeated": true`. A running call gives 202. A failed call gives 200 with `"state": "failed"` and its `code`. A test key sees only test calls, and nobody sees the calls of another client.

`"model_is_stopped": true` means that the version was stopped after this answer. Do not use the answer any more, and ask Multition why.

## What counts

Only an answered call counts, once, in the month in which it was accepted (time of East Africa). Refused and failed calls never count. When the calls of the month are used up you get 429 `calls_used_up` until the next month.

## Limits

| | |
| --- | --- |
| One request | 1 MB, and the rows that the model allows |
| Time | At most about 6 seconds. Set the time limit of your program to at least 15 seconds |
| At the same time | Two calls, of all clients together. The next one gets 503 `busy` |
| In one minute | The limit of your key, and 60 requests from one network address |

## Answers without a result

Every one has a `detail` in plain words. All but those of the key, the limits of a minute and a wrong address or method also have a `code`. Decide by the status and the `code`, not by the text. It never repeats a value that you sent.

| Status | `code` | What to do |
| --- | --- | --- |
| 202 | `running` | Ask again after `Retry-After` seconds |
| 400 | `request_number_missing`, `request_number_invalid`, `invalid_json`, `invalid_request` | Correct the request. The body has exactly `model` and `input` |
| 401 | | The key is wrong, old or blocked, or your client account is closed |
| 403 | | Your network address or your key is not allowed to do this |
| 403 | `test_key_needed` | Use a test key |
| 404 | `unknown_model` | You have no contract for this model and version today |
| 404 | `unknown_call` | You have no call with this ID |
| 404 | | The addresses are switched off, or the address is wrong |
| 409 | `stopped` | The version or your contract was stopped. Do not send it again |
| 410 | `answer_deleted` | See "Send it again" |
| 413 | `too_large` | Send less |
| 415 | `json_needed` | Set the `Content-Type` |
| 422 | `input_refused` | The input does not fit. `detail` names the field |
| 422 | `request_number_used` | Take a new request number for a new call |
| 429 | | Too many requests in this minute. Send it again later |
| 429 | `calls_used_up` | Wait for the next month, or ask for other terms |
| 502 | `model_failed`, `bad_answer` | Try again once, then tell us the `call_id` |
| 503 | `busy`, `unavailable`, `lost`, or none | Send it again after `Retry-After` seconds |
| 504 | `time_limit` | Send it again, with fewer rows if it happens often |
| 500 | `internal_error` | Send it again. If it stays, tell us the time and your request number |
