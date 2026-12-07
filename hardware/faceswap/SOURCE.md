# Where the surf clip comes from

`surfer.mp4` is "A Man Paddling Out on Surfboard" by Kindel Media, from Pexels:

- Page: https://www.pexels.com/video/a-man-paddling-out-on-surfboard-7425709/
- File: the SD download `7425709-sd_960_540_30fps.mp4` (960x540, 30 fps, 9 s, 2.0 MB),
  from https://videos.pexels.com/video-files/7425709/7425709-sd_960_540_30fps.mp4
- Licence: [Pexels License](https://www.pexels.com/license/): free to use and modify,
  for commercial and non-commercial purposes, no attribution required (given here anyway).
- Downloaded 2026-12-07.

It was chosen because a camera on the nose of the board points back at the surfer, so his
face is large and front-facing for the whole clip, which is what a face detector needs.

`surfer.json` is the "track" for it: the surfer's face box and eye centres for every frame,
made once with `surfcast faceswap --prepare hardware/faceswap/surfer.mp4` using MediaPipe's
face mesh (see the README, "Surf like a pro"). Regenerate it if the clip changes. The first
second, where the surfer is still far away, has no face and plays untouched.
