# Parent Update: v1.4

Videos processed at least as fast as a person counts them.

**Branch:** `v1.4.x`

## Version Goal

A person counts a 15-minute video in 15 minutes. Until now the software needed 19 to 31 minutes for the same video on a MacBook Pro, and longer on computers without a supported graphics chip. For this parent update, we want the software to be as fast as a person, and noticeably faster where possible, without the counts getting any less accurate.

---

## Unreleased

### What's added

- None

### Fixed

- Security: other people on the same network could read files on the computer that runs the software, by asking it for a specially written address. It now only hands out its own pages. We recommend updating.
- Security: a website open in the same browser could read the queue, the results and the live view. Only the software's own pages can now.
- Adding a video writes it to the disk once instead of twice. Large files are ready sooner, and no longer need double the free space for a moment.
- The drawing screen no longer redraws the picture all the time, only when something changes. This leaves more of the graphics chip for a video that is being processed at the same time.
- Videos that were stopped, failed or only predicted no longer leave large log files behind once you remove them from the queue or close the software. Your results stay as they are.

### What's removed

- Parts of the code, styles and two sample pictures that nothing used any more. Nothing changes in how the software looks or counts.

---

## v1.4.10

### What's added

- Recordings straight from a CCTV recorder can now be added without converting them first. This includes `.dav` files from Dahua and brands that use its recorders, such as many from CP Plus, `.h264` and `.h265` files from recorders that work with the XMEye app, and TS, ASF, MPG, FLV and several other formats. The pictures are not changed, and it takes about as long as copying the file.
- When a file cannot be read, the message now says what to do: export it as MP4 or AVI in the recorder's own player.

### Fixed

- Hikvision recordings that are named `.mp4` but are not real MP4 files now show the right length, and can be played on the drawing screen at once.

### What's removed

- None

---

## v1.4.9

### What's added

- Estimated processing times now take into account what the computer is dealing with. The software measures its speed for a second or two when you add a video and again when a video starts, so other open programs and battery power are included. Until the first video is finished on a computer, you see a range, such as "about 35 to 45 min", instead of one number that looks more certain than it is.
- Heat is taken into account as well. Laptops often slow down after a few minutes of hard work. The software learns by how much from finished videos, and allows for it in the estimates after two long videos that each started on a cool computer.

### Fixed

- The time left on the processing screen now follows the speed of the last three minutes instead of the average since the start, so it catches up sooner when the computer slows down or speeds up.
- Time that the computer was asleep no longer counts as processing time in the estimates.

### What's removed

- None

---

## v1.4.8

### What's added

- None

### Fixed

- Uploaded videos no longer pile up on the disk. The software keeps a copy of each video while it is open, but a crash, a force quit or closing the terminal window left those copies behind, often several GB each time. They are now also removed when the terminal window is closed on a Mac or Linux, and anything still left over is removed the next time the software starts. Your own videos and results are not touched.
- Previewing the counting lines is lighter, most of all on 4K videos. The picture saved for troubleshooting is much smaller, and only the 10 most recent previews keep their pictures.

### What's removed

- None

---

## v1.4.7

### What's added

- Videos are processed about a third faster on Macs with an Apple chip, with the same counts. Two copies of the part that finds vehicles now take turns on the frames of a video. This needs about 1.5 GB more memory. It is only used when enough memory is free, and stops by itself when memory runs low, so other programs stay usable. It does not apply when **Higher accuracy** is on.

### Fixed

- None

### What's removed

- None

---

## v1.4.6

### What's added

- **Prediction** switch on the first page, for when you want a feel for the numbers without waiting for the full count. The software counts only the first third of each video, and at least 3 minutes, and predicts the numbers for the whole video from that. A 15-minute video takes about a third of the usual time. Videos of 3 minutes or less are counted in full.
- Predicted numbers are marked as a prediction, not a full count, on the results page, in the queue, in the Excel file and in the WhatsApp message. The results page and the Excel file also show what was counted so far. Where there are too few vehicles to predict a number, they say "a few", or "none seen" when there were none so far. In tests on 4 videos, the predicted total was off by about 5% on average compared with the software's full count, a road by 9%, and one category on one road by 17%.
- **Count the Rest of the Video** on the results page of a prediction. It carries on from where the software stopped and gives the full count. The prediction is kept in its own folder, with "Prediction" in its name.

### Fixed

- None

### What's removed

- None

---

## v1.4.5

### What's added

- **Higher accuracy** switch on the first page. When it is on, every frame of every video is counted, exactly as in v1.4.4. When it is off, videos of 30 frames a second or more are processed in about half the time or less. It is off when the software starts. The results page and the Excel report say which one was used.
- Results are easier to find. They are now saved as `Final Results`, then the day (such as `25-12-2026`), then the time, then the name of the video. The time is when you started processing, so videos that you start together are in one folder. The ZIP from **Download results** has the same folders.
- `python tools/move_old_results.py --move` moves earlier results into the new folders. Without it, they stay where they are and keep working.

### Fixed

- Videos of 30 frames a second took about twice as long to process as videos of the same length with 15, as many cameras record. Unless **Higher accuracy** is on, they are now counted on every second frame, so the processing time follows the length of the video. This misses a few vehicles, mostly two-wheelers: about 1.5 to 3 in 100 on our test video. Videos below 30 frames a second are counted the same either way.

### What's removed

- None

---

## v1.4.4

### What's added

- None

### Fixed

- In queues, more of the vehicles that cross the line behind a truck or bus are counted. The software often took them for a vehicle it had just counted and lost sight of, even when that was a motorcycle and this a car.
- A vehicle close to the camera is less likely to be counted twice in a queue, when the software draws a second, much larger box around it.

### What's removed

- None

---

## v1.4.3

### What's added

- None

### Fixed

- Fast vehicles that come into the picture just before the line are now counted. The software was already following them, but only noticed them after they had crossed. This also makes the count depend less on exactly where the line is drawn.
- In slow, heavy traffic, vehicles that cross the line while hidden behind a truck or bus are now counted as soon as they come into view just past it. They used to be missed. This works on roads where nearly everyone crosses the line in the same direction.
- A few more vehicles are counted that the software saw but was not sure enough about, such as half-hidden cars, tankers and small goods vehicles.
- Trucks coming towards the camera are no longer counted as buses because of how they look from far away. The software now gives more weight to what a vehicle looks like up close, which also corrects some trucks counted as LCVs and some autos counted as two-wheelers.

### What's removed

- None

---

## v1.4.2

### What's added

- None

### Fixed

- Fast vehicles close to the camera were often not counted, mostly two-wheelers. The software lost sight of them for a moment as they crossed the line, and had forgotten which side they came from when it found them again. It now remembers.
- More ordinary cars are counted. Some were still left out because the software could not decide whether they were a hatchback, a sedan or an SUV. Totals will usually be a little higher than with v1.4.1.

### What's removed

- None

---

## v1.4.1

### What's added

- The speed test now also says which step holds a computer up: reading the video, finding vehicles, or counting. It lists the versions and hardware it ran on as well, so its output is all that is needed to find out why a computer is slow.

### Fixed

- Huts and stalls are no longer shown as trucks in the live preview. A box now only appears once something has moved. Vehicles that stay parked the whole time have no box either, and a waiting vehicle gets one when it sets off.
- Something that stands on a counting line without moving, such as a parked vehicle, is no longer counted when its box shakes across the line. This applies when it is still there five seconds later. A vehicle that drives over the line and then parks still counts once.
- A large car close to the camera could be counted up to four times while it waited on a line, because it was detected as several cars on top of each other. It now counts once.
- The totals in the live preview now follow the same rules as the report. Before, the preview also counted crossings that the report left out.

### What's removed

- None

---

## v1.4.0

### What's added

- Faster processing. On a MacBook Pro with an M2 Pro chip, 15-minute videos in 2880x1620 took 10 to 11 minutes instead of 29 to 31, and one in 1080p took 9 instead of 19. Large videos are now scaled down before the software looks for vehicles, and reading the video, finding vehicles and counting them happen at the same time instead of one after another. On a Mac, the part of the chip that is made for video now does the reading.
- Support for NVIDIA cards on Windows. `setup.bat` now checks for an NVIDIA card and installs the version of PyTorch that can use it. On computers that are already set up, run `setup.bat` again. Not yet tried on a Windows computer.
- Support for the graphics built into Intel processors, on Windows computers without an NVIDIA card. The software measures whether these or the processor itself is faster, and uses that. Run `setup.bat` again to get it. Not yet tried on a Windows computer.
- Speed test. `python tools/speed_test.py video.mp4` takes about a minute and says how long 15 minutes of that video would take on this computer.

### Fixed

- Large vehicles close to the camera were often missed in high-resolution videos.
- Many ordinary cars were left out of the counts, because the software was sure it saw a car but not whether it was a hatchback, a sedan or an SUV. Totals will usually be higher than with earlier versions.
- One truck or bus could be counted two to four times, because it was detected as several trucks next to each other.
- On Windows, NVIDIA cards were not used, even though v1.3.2 said they were. The version of PyTorch that `setup.bat` installed could only use the processor.
- A video that was stopped and carried on could continue up to about half a second away from where it stopped, so a vehicle crossing at that moment could be missed or counted twice. It now continues from the exact frame. For a long video, this can take up to a minute before processing starts again.
- Estimated processing times are now based on the picture size the software really checks. Videos processed with earlier versions are no longer used for the estimate, because they were slower. Earlier videos of the same size are used first, because large videos take longer to read.

### What's removed

- None

---
