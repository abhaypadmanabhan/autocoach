# Stage 2 API examples

One set of example requests and responses for the API shapes added or changed in stage 2
("Locked doors"). The backend, the web app and the iPhone app each test against these files, so a
shape cannot drift on one side only. Error files hold `status` (the HTTP status) and `body`.

Rules the examples show:

- `GET /quiz/sessions/{id}`: `correct_answer` and `explanation` are `null` for a question until it
  has been graded (`is_correct` is not `null`).
- Uploads start with `POST /documents/upload-url`; the file is then sent with one `PUT` to
  `signed_url` using the given headers; `POST /documents/register` finishes with `upload_id`.
- Limit refusals are HTTP 429 with `detail.error = "daily_limit_reached"` and `detail.type`.
- `DELETE /me` needs the body `{"confirm": "DELETE"}`.
