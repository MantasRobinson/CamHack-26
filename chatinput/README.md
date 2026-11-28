# chatinput: YouTube live chat as the input device

Viewers type `1+1` or `what's 7 + 2 - 4?`, and the chat layer **compiles** that into
an OOS-8 program (`LOADI 7 / ADDI 2 / SUBI 4 / OUT / HALT`). It doesn't work out the
answer: the CPU does. `!in 42` feeds the `IN` instruction, and `!run`, `!pause`,
`!step`, `!reset` and `!skip` are control commands (channel owner and moderators only).

```
python -m chatinput fake                          # type chat yourself, no quota used
python -m chatinput twitch <channel>              # Twitch chat: anonymous, no key, no quota
python -m chatinput twitch <channel> --memory lichess   # also load + run each job on the Lichess drive
$env:YOUTUBE_API_KEY="..."                        # Cloud project with YouTube Data API v3
python -m chatinput youtube https://youtube.com/live/VIDEO_ID
python -m chatinput youtube VIDEO_ID --poll       # REST polling fallback
```

For the control unit:
```python
chat = ChatInput(source); chat.start()
job = chat.next_job(timeout=None)   # mem.load(job.image); run from PC 0; tag OUT with job.id
chat.input_device.read()            # IN instruction; .available() is the ready flag
chat.next_control()                 # "run" / "pause" / ... or None
```

- **Quota:** 10,000 units a day per project, resetting at 08:00 UK. A `streamList` connection costs 5 units and stays open; polling costs 5 units per poll. `--budget` stops the program before it spends the whole quota.
- **Out-of-sync handling:**
  - Messages seen twice after a reconnect are dropped.
  - Chat posted before the computer started is skipped.
  - Late messages are logged with their delay.
  - Each viewer has a cooldown.
  - The queues have a size limit and refuse new items when full.
