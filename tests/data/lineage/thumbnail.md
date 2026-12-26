# Thumbnail dispatch

Run `python3 -m unittest`. The dispatcher immediately starts every job returned by
`batch(free, queued, urgent, retry)`. All queued jobs in a batch have the same flags.
The dispatcher never trims the result. This release only targets the 8-slot pool.

## Release policy

Inputs are integer free slots (0..8), integer queued jobs (0..12) and Boolean flags.
Start as many queued jobs as possible without exceeding free slots or the batch cap of four.
For ordinary work leave two free slots for priority traffic. If fewer than two are free, start no ordinary jobs.
Urgent work may use every free slot subject to the batch cap.
Retries are subject to the ordinary reservation. They can arrive marked urgent.
