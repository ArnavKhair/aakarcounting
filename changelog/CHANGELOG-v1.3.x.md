# Parent Update: v1.3

Results that are easy to read and easy to pass on.

**Branch:** `v1.3.0`

## Version Goal

Until now a finished run left a handful of loose CSV files in a folder named with a random id, in the model's own vocabulary. For this parent update, we want the results to arrive the way Aakar uses them: one clearly named place per video, a report that opens in Excel, Aakar's own vehicle categories, and a quick way to share an overview on the channels people already use, starting with WhatsApp.

---

## Unreleased

### What's added

- Video queue. Add as many videos as you like on the upload screen, by choosing several files or dropping them in. They are processed one after another, and each one gets its own results page and Excel report as before.
- Setup screen. After uploading, a grid shows the first frame of every video. Click a video to draw its road areas and counting lines; saving takes you to the next one that still needs drawing. The grid then shows every video with its roads and lines marked, and processing can only start once all of them are ready.
- Estimated processing time before you start. The setup screen shows how long each video will take and the total for all of them, based on how fast this computer processed earlier videos. On a computer that has not processed any, a short speed test is used instead.
- Finish time. The setup screen says what time the videos will be done if you start now. The processing screen keeps the finish time of the current video and of the whole queue up to date.
- Times of day are shown in 12-hour format with AM and PM.
- Much faster processing on computers with a supported graphics chip: Apple's own chips and NVIDIA cards. It is used automatically. On a MacBook Pro with an M2 Pro chip, a 15-minute video in 2880x1620 took 31 minutes instead of 207. Other computers work as before.
- A quiet chime when a video is done, on whichever screen is open, and a lower one if a video fails. The browser tab has to stay open to hear it.
- Queue panel on the processing screen. Drag the waiting videos into a different order, or use the arrows. Waiting videos can be removed, and finished ones link to their results. The video being processed stays where it is.
- One ZIP for the whole queue. The download button, on the processing screen and on every results page, gives a single ZIP with a folder for each finished video, holding its Excel report and per-frame detections. It can be downloaded at any time, and the button shows how many videos are in it, for example "Download results (3 of 5)".
- Add videos while the queue is running. They are uploaded and drawn in the same way, and join the end of the queue.
- The queue keeps running when the browser tab is closed. Open the page again to see where it is. The app itself has to stay open.
- Stop one video and move on to the next, or stop the whole queue and start it again later. A stopped video carries on from where it was. If a video fails, the queue carries on with the next one, and the failed video can be tried again.
- Drawing starts straight away on the first frame. Videos the browser cannot play no longer have to be converted first.

### Fixed

- A video that was stopped and carried on could miss vehicles that were in view at that moment. The counts are now the same as for a video that was never stopped.
- The processing speed and time left on the processing screen were wrong for a video that was carried on part way.
- The elapsed time and processing FPS in the results included the time a video was paused, and left out the time before it was stopped.
- One vehicle could be detected twice in the same frame under two names, for example as a Hatchback and as a Sedan. Only the surer of the two is kept now, so counts can differ slightly from earlier versions.
- Error messages on the upload, processing and results screens were shown as plain text at the bottom of the page. They now appear in a red bar at the top.

### What's removed

- The Overview sheet in the Excel report. The report now opens on By Road, which has the totals for every road. The video's name and the time it finished are in the name of its folder.
- Closing or refreshing the processing page no longer stops the run. Use the stop buttons.
- The separate ZIP for each video. Each video's own folder is still saved under `Final Results`.
- The "Resume Previous Session?" question on the upload screen. A stopped video now has a Resume button in the queue.

---

## v1.3.1

### What's added

- Download results (ZIP). One button on the results page downloads a ZIP file with the Excel report and the per-frame detections, named after the video and the time it finished. It works from any computer that has the page open.

### Fixed

- If the Excel report cannot be written, the run's CSV files are kept in its `outputs` folder, and no incomplete results folder is left behind.

### What's removed

- The "Open folder" button, which opened a folder only on the computer running the software.
- The `raw data` folder and the separate Excel report, Crossings CSV and Summary JSON buttons. The counted vehicles are in the report's Crossings sheet, and the per-frame detections are in the ZIP.

---

## v1.3.0

### What's added

- Final Results folder. Every finished run now produces one folder under `Final Results/`, named after the video and the time it finished. It holds `Traffic Count Report.xlsx` and a `raw data` folder with the crossings, the per-frame detections and the run summary.
- Excel report with three sheets: an Overview (video, date, length, totals per road), By Road (every vehicle category against every road, with totals), and Crossings (one row per counted vehicle with its time, road and category).
- Copy for WhatsApp. A button on the results page copies an overview of the run, with a breakdown for each road, formatted so it pastes into a WhatsApp chat with bold headings and bullet lists.
- Aakar's vehicle categories. The report, the copied message and the results page now use Aakar's 16 categories instead of the model's own names, and each category shows the model's classification behind it in brackets. Six categories the model cannot separate yet (Taxi, Goods Auto, Govt. Bus, Mini LCV, 3 Axle Truck, MAV) show a dash, and their vehicles are counted in the neighbouring category named in the note.
- The results page is headed "Final Results" and shows the video's real name and the date it was processed. It has buttons for the Excel report and for opening the results folder.
- The video's original file name, the time of the run, the video length and the app version are saved with the results.
- The Excel report needs one new package. Run `setup.bat` (or `setup.sh`) once after updating. Without it a run still finishes and keeps its raw data, and the results page says the report could not be written.

### Fixed

- "Counting Method" on the results page always showed "N/A".
- The Crossings CSV download only worked by accident on Windows, and a crafted download link could reach files outside the results folder. Downloads are now limited to a fixed list of result files.

### What's removed

- `vehicle_summary.csv` and `canonical_summary.csv` are no longer written. The Excel report and `summary.json` carry the same numbers.

---
