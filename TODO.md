# To do

- Give the nightly job its own copy of the repo, and have it build that copy and run it. It now runs
  `sync_check.py` from the working folder, so it uses whatever branch or unfinished edits are there at 3:00 AM.
  - Do the same for the 15-minute watcher (`Music Library Watch.app`), which also runs from the working folder.
  - Rebuilding an app means granting it access to Music's library folder again, so update the scripts
    without rebuilding the app unless the app's own source has changed.
