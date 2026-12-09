# Email Scheduler

First time: copy the examples and fill them in (these copies are git-ignored):
```
cp config.example.json config.json
cp emails.example.txt emails.txt
cp message.example.txt message.txt
```

Edit these when needed:
- `emails.txt`: one per line, `email, First Name`
- `message.txt`: `Subject:` line, optional `From-Name:` line, blank line, then the body (`{name}` = first name)
- `attachments/`: every file in here is attached

Commands (run inside this folder):
```
python3 schedule.py "tomorrow 09:30"          # 1st email 09:30, then every 5 min
python3 schedule.py "2026-12-09 10:00" --gap 10
python3 schedule.py "tomorrow 09:30" --dry-run # preview only
python3 schedule.py now --test me@gmail.com    # one test email to yourself
python3 schedule.py --status                   # progress of last batch
python3 schedule.py --cancel                   # cancel unsent emails of last batch
python3 schedule.py --check                    # test connection
```
Google sends the emails, so the Mac can be off after the command finishes.
One-time setup: paste google_apps_script.gs into a Google Sheet's Apps Script, run `setup`,
deploy as a Web app (Execute as: Me, Access: Anyone), and put the URL + token in config.json.
