[![license](https://img.shields.io/badge/license-%20MIT-blue.svg)](../master/LICENSE)

# Stop Motion Blender

A [Blender](https://www.blender.org) add-on for shooting stop motion animation: a real-time live
view of the camera with onion skinning, frame capture, review and playback, all inside the Image
Editor. The captured frames end up in the Video Sequencer, so the film can be edited, given sound
and rendered with the tools Blender already has.

![The add-on in the Image Editor, with its panels in the sidebar](images/stop-motion.png)

> Suggestions, issues and forks are welcome.

Requires Blender 5.0 or newer (developed and tested on 5.2), Linux, `ffmpeg` and `v4l-utils`.
See [INSTALL](INSTALL) for the setup.

## In pictures

The screenshots show the sample sequence that comes with the repository (`sample/bounce`); they are
made by `tests/readme_screenshots.py`.

**Onion skin.** The frames before the current one show through it, so the next pose can be judged
against the last ones. Here the three frames before frame 14:

![Onion skin](images/onion-skin.png)

**Difference.** One of the blend modes: only what changed between two frames lights up. Handy for
lining a shot up again after the set was bumped.

![Difference blend mode](images/difference.png)

**Guides.** Aspect ratio mask, grid, safe areas and centre cross. They are never part of the
captured frames.

![Guides](images/guides.png)

**Sketch.** Draw arcs and marks for the next poses straight over the view, one sketch per frame.

![Sketching over the view](images/sketch.png)

**3D draft.** Block the shot out in 3D, and the draft lies over the view as a ghost: the grey ball is
the stand-in on this frame, the line is its path with a mark for every frame, and the ring is where
the puppet has to be now.

![3D draft with steps per frame](images/draft.png)

**3D Viewport and Grease Pencil.** Looking through the camera, the live view or the captured frame
is behind the 3D scene. Stand-ins are matched to the set here, and Grease Pencil drawings are made
on the frames of the take.

![The take in the 3D Viewport, with a stand-in and a Grease Pencil stroke](images/viewport.png)

**Motion tracking.** The take is a Movie Clip that grows with every captured frame, so Blender's
tracker, stabiliser, masks and compositor work on it. Here both ends of the stick are tracked:

![Tracking in the Movie Clip Editor](images/tracking.png)

## Using it

Open an **Image Editor**, press **N** for the sidebar and pick the **Stop Motion** tab.

1. **Camera**: choose the camera and resolution and press *Connect Camera*. The live view appears
   in the editor. *Test pattern* as source gives a moving picture without a camera.
2. **Take**: choose the directory for the frames and press *Capture Frame* (keypad Enter) for
   every pose. The previous frame shows through the live view, so you see how far you moved.
3. **Animation**: step through the frames, play them back, and adjust the onion skin.
4. **Export**: render a movie, or write a numbered image sequence.

### Features

| | |
|---|---|
| Live view | Camera frame rate, drawn with the GPU; zoom and pan with the usual Image Editor controls to punch in |
| Onion skin | The previous 1 to 5 frames through the live view, with adjustable opacity; optionally also while stepping through captured frames |
| Blend modes | Onion skin, difference (line a shot up again after a bump), lights prominent, darks prominent |
| Capture | PNG or JPEG; averaging of up to 60 video frames against camera noise; shooting on ones, twos, ... |
| Editing | Reshoot a frame, delete it (the file goes to `deleted/`), restore it, hold a frame longer |
| Import | Add the images of an earlier project to the take, or rebuild a take from its directory |
| Review | Step, short play of the last frames, play all, loop, toggle and auto toggle between live and the last frame; scrubbing the timeline steps through the take as well |
| Guides | Aspect ratio mask, grid, safe areas, centre cross (never in the captured frames) |
| Camera settings | Exposure, white balance, focus, ... of the camera, stored in the scene and restored on connect |
| Time-lapse | Capture at a fixed interval, optionally for a number of frames |
| X-sheet | One row per picture with its timeline frame, hold and a note; click a row to show the frame |
| Exposure | Clipping view: blown-out highlights red, crushed shadows blue |
| Reference | An image or image sequence over the view, with opacity, scale and offset (rotoscoping, lining up with an earlier shot) |
| Sketch | Draw, line and erase straight over the live view, one sketch per frame, stored as Blender annotations |
| High-res camera | A DSLR next to the live view: a capture command (gphoto2 by default) per frame, or a watched directory; the high-res files can be exported as image sequence |
| Export | H.264 movie with the sound of the Video Sequencer, or a numbered image sequence |

Sound (dialogue for lip sync, music) is added with the speaker button in the Animation panel or as
a sound strip in the Video Sequencer; it plays along with the frames and is part of the movie.

### Working with the rest of Blender

The **Blender Tools** and **Sketch** panels hand the take to Blender's own tools:

| | |
|---|---|
| Motion tracking, stabilising, masks | *Open in Movie Clip Editor* makes the take a Movie Clip. It grows with the take and keeps its tracking data |
| 3D | *Use as Camera Background* puts the take behind the 3D camera, to match objects and animation to the shot frames |
| Compositor | *Set Up Compositor* builds a node tree with the take as input: plain, stabilised, keyed over a background (green screen), or with the 3D scene rendered over it |
| Grease Pencil | *Draw With Grease Pencil* places a Grease Pencil object in front of the camera and switches a 3D Viewport to Draw mode; every frame of the take gets its own drawing |
| 3D draft | Block the shot out in 3D first, see below |
| Rendering | With *Through Compositor* in the Export panel, Render Movie renders the node tree instead of the plain take |

For these tools a `sequence/` directory with gapless numbered links to the frames (held frames
repeated) is kept inside the take directory.

### Drafting a shot in 3D

A shot can be planned in 3D and then animated to that plan, frame by frame:

1. Open a 3D Viewport and look through the camera (keypad 0). The *3D Draft* panel in its sidebar
   (tab *Stop Motion*) shows the live view behind the 3D scene, so the camera and stand-in objects
   can be matched to the real set.
2. Animate the stand-ins: a box for the puppet, an armature, Grease Pencil drawings.
3. *Range From Animation*, then *Update Draft*: the scene is rendered through the camera for every
   frame of the draft.
4. Back in the Image Editor the draft of the frame that is shot next lies over the live view as a
   ghost. Everything that moves in the draft (objects and bones) has its path drawn, with a mark for
   every frame and a ring where it has to be in this frame. Move the puppet to the ring, capture,
   and the draft moves on to the next frame.

### Trying it without a camera

`sample/bounce/` holds 25 images, one second at 25 fps. Import them with *Take > Import Images*,
switch on *Animation > On Captured Frames* and step through them to see the onion skin at work.

### Keypad

With the mouse over the stop motion view:

| Key | Action |
|---|---|
| Enter | Capture a frame |
| 1 / 2 | Step back / forward |
| 3 | Go to the live view |
| 4 | Hold to see the last frame (or the live view, when on a frame) |
| 5 | Auto toggle between live and the last frame |
| 0 | Short play |
| 7 | Play all |
| + / - | Onion skin opacity |

The keys can be changed in the Blender preferences under Keymap (search for "stopmotion").

## Not there yet

Compared to a dedicated program such as Dragonframe, these are still missing: DSLR and mirrorless
cameras as live view (they can take the high-res picture, the live view needs a webcam or a
capture card), macOS and Windows, lighting (DMX) and motion control, stereoscopic shooting,
dialogue track reading, video files as reference layer and multiple exposures per frame.

High-res capture has been tested with a stand-in for the capture command and with files dropped in
a watched directory, not yet with a real camera through gphoto2.

## Development

The add-on lives in `stop_motion/`:

| File | |
|---|---|
| `feed.py` | Camera discovery and the ffmpeg process that streams frames |
| `liveview.py` | Camera connection and drawing in the Image Editor |
| `take.py` | The take: capture, editing, import, time-lapse, Video Sequencer |
| `view.py` | Onion skin, blend modes, stepping, playback, keypad |
| `guides.py` | Composition guides |
| `controls.py` | Camera settings |
| `export.py` | Movie and image sequence export |
| `integrate.py` | Movie Clip, camera background and compositor setups |
| `sketch.py` | Sketching over the view and the Grease Pencil setup |
| `hires.py` | High-res captures from a second camera |
| `draft.py` | 3D draft: ghost and steps per frame, picture in the 3D Viewport |

Run the tests with

    python3 tests/run.py

This starts Blender with an empty temporary configuration. A fake camera with known pictures takes
the place of the real one, so no camera is needed. The first part runs headless; the second part
opens a Blender window for a few seconds, reads the drawn pixels back and presses keys through
Blender's event simulation (`--headless-only` skips it).

`tests/feature_tour.py` walks through every feature on real footage, for instance the frames of a
stop motion film, and writes a report with screenshots:

    blender --enable-event-simulate --python tests/feature_tour.py -- FRAMES_DIR [--sound FILE] [--camera]
