# Parent Update: v1.4

Videos processed at least as fast as a person counts them.

**Branch:** `v1.4.x`

## Version Goal

A person counts a 15-minute video in 15 minutes. Until now the software needed 19 to 31 minutes for the same video on a MacBook Pro, and longer on computers without a supported graphics chip. For this parent update, we want the software to be as fast as a person, and noticeably faster where possible, without the counts getting any less accurate.

---

## Unreleased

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
