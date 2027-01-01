"""Headless tests of the take logic. Run through tests/run.py."""

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bpy
import numpy as np

import numpy as np  # noqa: F811
from common import (FakeFeed, check_color, connect_fake, fresh_scene, halves, run_sync, solid,
                    test, controls, integrate, liveview, sketch, take)
from stop_motion import feed as feed_module

RED, GREEN, BLUE, WHITE = (220, 30, 20), (20, 200, 40), (10, 40, 230), (250, 250, 250)


def capture(scene, fake, color):
    fake.show(solid(color))
    assert bpy.ops.stopmotion.capture() == {'FINISHED'}


def names(scene):
    return [frame.name for frame in scene.sm_take.frames]


def strip_files(scene):
    strip = take.find_strip(scene)
    return [element.filename for element in strip.elements] if strip else []


def disk_color(scene, index):
    array = take.load_frame(take.frame_path(scene, scene.sm_take.frames[index]))
    return tuple(array[0, 0, :3])


@test
def capture_requires_camera():
    scene = fresh_scene()
    try:
        bpy.ops.stopmotion.capture()
    except RuntimeError as error:
        assert "Connect the camera" in str(error)
    else:
        raise AssertionError("capturing without a camera must fail")
    assert len(scene.sm_take.frames) == 0


@test
def capture_saves_exact_pixels():
    scene = fresh_scene()
    fake = connect_fake(scene)
    picture = halves(RED, BLUE)
    picture[0, 0, :3] = (1, 2, 3)  # top left corner
    fake.show(picture)
    bpy.ops.stopmotion.capture()
    path = take.frame_path(scene, scene.sm_take.frames[0])
    assert os.path.exists(path) and path.endswith(".png")
    take.rt.arrays.clear()
    loaded = take.load_frame(path)
    assert loaded.shape == picture.shape
    assert np.array_equal(loaded[..., :3], picture[..., :3]), "PNG must be lossless and not flipped"


@test
def capture_jpeg():
    scene = fresh_scene()
    scene.sm_take.file_format = 'JPEG'
    fake = connect_fake(scene)
    capture(scene, fake, GREEN)
    assert names(scene)[0].endswith(".jpg")
    check_color(disk_color(scene, 0), GREEN, "jpeg colour", tolerance=6)


@test
def capture_appends_and_returns_to_live():
    scene = fresh_scene()
    fake = connect_fake(scene)
    for color in (RED, GREEN, BLUE):
        capture(scene, fake, color)
    tk = scene.sm_take
    assert len(tk.frames) == 3 and tk.cursor == 3 and take.is_live(tk)
    assert [disk_color(scene, i) for i in range(3)] == [RED, GREEN, BLUE]
    assert scene.frame_end == 3 and scene.frame_current == 4
    assert strip_files(scene) == names(scene)
    assert (scene.render.resolution_x, scene.render.resolution_y) == (fake.width, fake.height)


@test
def averaging_reduces_noise():
    scene = fresh_scene()
    fake = connect_fake(scene)
    fake.queue = [solid((100, 100, 100)), solid((110, 100, 100)), solid((120, 100, 100)),
                  solid((130, 100, 100))]
    scene.sm_take.average = 4
    bpy.ops.stopmotion.capture()
    check_color(disk_color(scene, 0), (115, 100, 100), "mean of four frames", tolerance=1)


@test
def hold_extends_timeline():
    scene = fresh_scene()
    fake = connect_fake(scene)
    for color in (RED, GREEN, BLUE):
        capture(scene, fake, color)
    tk = scene.sm_take
    tk.frames[1].hold = 3
    a, b, c = names(scene)
    assert strip_files(scene) == [a, b, b, b, c]
    assert scene.frame_end == 5
    assert [take.timeline_to_index(tk, f) for f in range(1, 7)] == [0, 1, 1, 1, 2, 3]
    assert [take.index_to_timeline(tk, i) for i in range(4)] == [1, 2, 5, 6]


@test
def shoot_on_twos():
    scene = fresh_scene()
    fake = connect_fake(scene)
    scene.sm_take.default_hold = 2
    capture(scene, fake, RED)
    capture(scene, fake, GREEN)
    a, b = names(scene)
    assert strip_files(scene) == [a, a, b, b] and scene.frame_end == 4


@test
def timeline_and_cursor_follow_each_other():
    scene = fresh_scene()
    fake = connect_fake(scene)
    for color in (RED, GREEN, BLUE):
        capture(scene, fake, color)
    tk = scene.sm_take
    tk.cursor = 1
    assert scene.frame_current == 2
    scene.frame_set(3)
    assert tk.cursor == 2
    scene.frame_set(4)
    assert take.is_live(tk)


@test
def reshoot_replaces_frame():
    scene = fresh_scene()
    fake = connect_fake(scene)
    for color in (RED, GREEN, BLUE):
        capture(scene, fake, color)
    tk = scene.sm_take
    old = names(scene)[1]
    tk.cursor = 1
    fake.show(solid(WHITE))
    assert bpy.ops.stopmotion.reshoot() == {'FINISHED'}
    assert len(tk.frames) == 3 and tk.cursor == 1
    assert [disk_color(scene, i) for i in range(3)] == [RED, WHITE, BLUE]
    directory = take.take_dir(scene)
    assert not os.path.exists(os.path.join(directory, old))
    assert os.path.exists(os.path.join(directory, "deleted", old))
    assert strip_files(scene) == names(scene)
    tk.cursor = 3
    assert not bpy.ops.stopmotion.reshoot.poll(), "nothing to reshoot in live view"


@test
def delete_and_restore():
    scene = fresh_scene()
    fake = connect_fake(scene)
    for color in (RED, GREEN, BLUE):
        capture(scene, fake, color)
    tk = scene.sm_take
    original = names(scene)
    tk.frames[1].hold = 2
    tk.cursor = 1
    bpy.ops.stopmotion.delete()
    assert names(scene) == [original[0], original[2]] and tk.cursor == 1
    tk.cursor = len(tk.frames)
    bpy.ops.stopmotion.delete()  # in live view: deletes the last frame
    assert names(scene) == [original[0]] and take.is_live(tk)
    assert strip_files(scene) == names(scene) and scene.frame_end == 1
    bpy.ops.stopmotion.restore()
    bpy.ops.stopmotion.restore()
    assert names(scene) == original
    assert tk.frames[1].hold == 2
    assert [disk_color(scene, i) for i in range(3)] == [RED, GREEN, BLUE]
    assert not bpy.ops.stopmotion.restore.poll()
    assert scene.frame_end == 4


@test
def delete_everything():
    scene = fresh_scene()
    fake = connect_fake(scene)
    capture(scene, fake, RED)
    bpy.ops.stopmotion.delete()
    assert len(scene.sm_take.frames) == 0 and take.find_strip(scene) is None
    assert not bpy.ops.stopmotion.delete.poll()
    capture(scene, fake, GREEN)  # and the take still works afterwards
    assert len(scene.sm_take.frames) == 1 and len(strip_files(scene)) == 1


@test
def scan_directory():
    scene = fresh_scene()
    fake = connect_fake(scene)
    for color in (RED, GREEN, BLUE):
        capture(scene, fake, color)
    original = names(scene)
    scene.sm_take.frames.clear()
    bpy.ops.stopmotion.scan()
    assert names(scene) == original and strip_files(scene) == original
    assert take.is_live(scene.sm_take)


def write_images(directory, entries, file_format='PNG'):
    """entries: (file name, colour) pairs written as image files."""
    os.makedirs(directory, exist_ok=True)
    for name, color in entries:
        take.save_frame(solid(color), os.path.join(directory, name), file_format, 95)


@test
def import_images_from_another_project():
    import tempfile
    scene = fresh_scene()
    source = tempfile.mkdtemp(prefix="sm_test_take_")
    # names that only sort right when numbers are compared as numbers
    write_images(source, [("shot_10.png", BLUE), ("shot_2.png", GREEN), ("shot_1.png", RED)])
    with open(os.path.join(source, "notes.txt"), "w") as handle:
        handle.write("not an image")
    assert bpy.ops.stopmotion.import_images(directory=source) == {'FINISHED'}
    tk = scene.sm_take
    assert len(tk.frames) == 3
    assert [disk_color(scene, i) for i in range(3)] == [RED, GREEN, BLUE]
    directory = take.take_dir(scene)
    assert all(os.path.exists(os.path.join(directory, name)) for name in names(scene)), \
        "the images are copied to the take directory"
    assert sorted(os.listdir(source)) == ["notes.txt", "shot_1.png", "shot_10.png", "shot_2.png"], \
        "the other project is left alone"
    assert strip_files(scene) == names(scene) and scene.frame_end == 3
    assert (scene.render.resolution_x, scene.render.resolution_y) == (64, 48)
    assert tk.cursor == 2, "without a camera the last imported frame is shown"
    view_image = bpy.data.images[liveview.IMAGE_NAME]
    assert tuple(view_image.size) == (64, 48), "the view takes the size of the images"


@test
def import_selected_images_after_captures():
    import tempfile
    scene = fresh_scene()
    fake = connect_fake(scene)
    capture(scene, fake, WHITE)
    source = tempfile.mkdtemp(prefix="sm_test_take_")
    write_images(source, [("a.png", RED), ("b.png", GREEN), ("c.png", BLUE)])
    bpy.ops.stopmotion.import_images(directory=source, files=[{"name": "c.png"}, {"name": "a.png"}])
    tk = scene.sm_take
    assert [disk_color(scene, i) for i in range(3)] == [WHITE, RED, BLUE], "only the selected, in order"
    assert take.is_live(tk), "with a camera the view goes back to live"
    capture(scene, fake, GREEN)  # capturing goes on after the imported frames
    assert [disk_color(scene, i) for i in range(4)] == [WHITE, RED, BLUE, GREEN]
    assert len(set(names(scene))) == 4


@test
def import_before_shown_frame():
    import tempfile
    scene = fresh_scene()
    fake = connect_fake(scene)
    capture(scene, fake, RED)
    capture(scene, fake, BLUE)
    source = tempfile.mkdtemp(prefix="sm_test_take_")
    write_images(source, [("1.png", GREEN), ("2.png", WHITE)])
    scene.sm_take.cursor = 1
    bpy.ops.stopmotion.import_images(directory=source, position='CURSOR')
    assert [disk_color(scene, i) for i in range(4)] == [RED, GREEN, WHITE, BLUE]
    assert strip_files(scene) == names(scene)


@test
def import_converts_other_formats():
    import tempfile
    scene = fresh_scene()
    source = tempfile.mkdtemp(prefix="sm_test_take_")
    write_images(source, [("old_001.bmp", RED)], 'BMP')
    write_images(source, [("old_002.jpeg", GREEN)], 'JPEG')
    bpy.ops.stopmotion.import_images(directory=source)
    assert [os.path.splitext(name)[1] for name in names(scene)] == [".png", ".jpg"]
    check_color(disk_color(scene, 0), RED, "converted bmp")
    check_color(disk_color(scene, 1), GREEN, "copied jpeg", tolerance=6)


@test
def import_rejects_bad_input():
    import tempfile
    scene = fresh_scene()
    empty = tempfile.mkdtemp(prefix="sm_test_take_")
    for directory, message in ((empty, "No images"), ("/does/not/exist", "Pick a directory"),
                               (take.take_dir(scene), "take directory already")):
        os.makedirs(take.take_dir(scene), exist_ok=True)
        try:
            bpy.ops.stopmotion.import_images(directory=directory)
        except RuntimeError as error:
            assert message in str(error), str(error)
        else:
            raise AssertionError("importing from %s must fail" % directory)
    assert len(scene.sm_take.frames) == 0


@test
def frames_load_from_disk_on_demand():
    scene = fresh_scene()
    fake = connect_fake(scene)
    capture(scene, fake, RED)
    take.rt.arrays.clear()
    assert take.frame_array(scene, 0) is None  # not decoded yet, load is queued
    take.load_pending()
    check_color(take.frame_array(scene, 0)[0, 0], RED, "decoded frame")
    assert take.frame_array(scene, 5) is None


@test
def unsaved_file_uses_temp_directory():
    scene = fresh_scene()
    scene.sm_take.directory = "//stop_motion/take_01/"
    assert not take.take_dir(scene).startswith("//")
    assert os.path.isabs(take.take_dir(scene))


@test
def feed_failure_disconnects():
    scene = fresh_scene()
    fake = connect_fake(scene)
    fake.error = "camera unplugged"
    fake.running = False
    liveview.tick()
    assert not liveview.is_connected() and liveview.rt.error == "camera unplugged"


@test
def real_feed_test_pattern():
    """The real ffmpeg reader, on the generated test pattern."""
    if not shutil.which("ffmpeg"):
        print("        (skipped: ffmpeg not installed)")
        return
    source = feed_module.Feed('TEST', '', 320, 240, 30)
    assert source.start(), source.error
    try:
        frames = source.wait_frames(3, timeout=10.0)
        assert len(frames) == 3 and frames[0].shape == (240, 320, 4)
        assert not np.array_equal(frames[0], frames[2]), "the pattern moves"
        flipped = feed_module.Feed('TEST', '', 320, 240, 30, flip_v=True)
        assert "vflip" in " ".join(flipped._command())
    finally:
        source.stop()
    assert not source.running


@test
def real_feed_reports_bad_device():
    if not shutil.which("ffmpeg"):
        return
    source = feed_module.Feed('V4L2', '/dev/video_does_not_exist', 320, 240, 30)
    source.start()
    assert source.wait_frames(1, timeout=10.0) == []
    assert source.error
    source.stop()


@test
def x_sheet_follows_the_view_and_keeps_notes():
    scene = fresh_scene()
    fake = connect_fake(scene)
    for color in (RED, GREEN, BLUE):
        capture(scene, fake, color)
    tk = scene.sm_take
    tk.frames[1].note = "blink"
    tk.sheet_index = 1  # clicking a row
    assert tk.cursor == 1 and scene.frame_current == 2
    tk.cursor = 0  # stepping in the view
    assert tk.sheet_index == 0
    tk.cursor = 3  # live: the last row stays highlighted
    assert tk.sheet_index == 2
    tk.cursor = 1
    bpy.ops.stopmotion.delete()
    assert [frame.note for frame in tk.frames] == ["", ""]
    bpy.ops.stopmotion.restore()
    assert [frame.note for frame in tk.frames] == ["", "blink", ""], "notes survive delete and restore"


@test
def export_image_sequence():
    import tempfile
    scene = fresh_scene()
    fake = connect_fake(scene)
    for color in (RED, GREEN, BLUE):
        capture(scene, fake, color)
    tk = scene.sm_take
    tk.frames[1].hold = 2
    tk.cursor = 0
    bpy.ops.stopmotion.delete()  # file names no longer start at 1
    target = tempfile.mkdtemp(prefix="sm_test_take_")
    ex = scene.sm_export
    ex.sequence_directory = target
    ex.sequence_prefix = "shot_"
    ex.sequence_start = 101
    assert bpy.ops.stopmotion.export_sequence() == {'FINISHED'}
    assert sorted(os.listdir(target)) == ["shot_0101.png", "shot_0102.png", "shot_0103.png"]
    colors = [tuple(take.load_frame(os.path.join(target, name))[0, 0, :3])
              for name in sorted(os.listdir(target))]
    assert colors == [GREEN, GREEN, BLUE], "take order, held frame repeated"
    ex.sequence_directory = take.take_dir(scene)
    try:
        bpy.ops.stopmotion.export_sequence()
    except RuntimeError as error:
        assert "another directory" in str(error)
    else:
        raise AssertionError("exporting into the take directory must fail")


@test
def render_movie():
    import json
    import subprocess
    import tempfile
    scene = fresh_scene()
    fake = connect_fake(scene)
    for color in (RED, GREEN, BLUE):
        capture(scene, fake, color)
    scene.sm_take.frames[2].hold = 3
    scene.render.fps = 12
    movie = os.path.join(tempfile.mkdtemp(prefix="sm_test_take_"), "film.mp4")
    scene.sm_export.movie_path = movie
    assert bpy.ops.stopmotion.render_movie() == {'FINISHED'}
    assert os.path.getsize(movie) > 0
    if not shutil.which("ffprobe"):
        return
    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
         "stream=codec_name,width,height,nb_read_frames,r_frame_rate", "-of", "json", movie],
        capture_output=True, text=True).stdout)["streams"][0]
    assert probe["codec_name"] == "h264", probe
    assert (probe["width"], probe["height"]) == (64, 48), probe
    assert int(probe["nb_read_frames"]) == 5, "3 pictures, the last held 3 frames: %s" % probe
    assert probe["r_frame_rate"] == "12/1", probe
    # the middle of the film is the second picture
    frame = subprocess.run(["ffmpeg", "-v", "error", "-i", movie, "-vf", "select=eq(n\\,1)",
                            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           capture_output=True).stdout
    check_color(frame[:3], GREEN, "second frame of the movie", tolerance=12)


def sequence_listing(scene):
    directory = integrate.sequence_dir(scene)
    return {name: os.path.basename(os.readlink(os.path.join(directory, name)))
            for name in sorted(os.listdir(directory))}


@test
def numbered_sequence_mirrors_the_take():
    scene = fresh_scene()
    fake = connect_fake(scene)
    for color in (RED, GREEN, BLUE):
        capture(scene, fake, color)
    a, b, c = names(scene)
    assert not os.path.exists(integrate.sequence_dir(scene)), "only made once it is needed"
    first, count, error = integrate.conform(scene)
    assert error is None and count == 3 and first.endswith("0001.png")
    assert sequence_listing(scene) == {"0001.png": a, "0002.png": b, "0003.png": c}
    check_color(take.load_frame(os.path.join(integrate.sequence_dir(scene), "0002.png"))[0, 0],
                GREEN, "the link leads to the frame")
    # from here on it follows every change of the take by itself
    scene.sm_take.frames[0].hold = 2
    assert sequence_listing(scene) == {"0001.png": a, "0002.png": a, "0003.png": b, "0004.png": c}
    scene.sm_take.cursor = 1
    bpy.ops.stopmotion.delete()
    assert sequence_listing(scene) == {"0001.png": a, "0002.png": a, "0003.png": c}
    capture(scene, fake, WHITE)
    assert list(sequence_listing(scene)) == ["0001.png", "0002.png", "0003.png", "0004.png"]


@test
def take_as_movie_clip_for_tracking():
    scene = fresh_scene()
    fake = connect_fake(scene)
    for color in (RED, GREEN):
        capture(scene, fake, color)
    clip, error = integrate.get_clip(scene)
    assert error is None and clip.name == integrate.CLIP_NAME
    assert clip.frame_duration == 2 and tuple(clip.size) == (64, 48) and clip.frame_start == 1
    assert scene.active_clip == clip
    track = clip.tracking.tracks.new(name="puppet", frame=1)
    capture(scene, fake, BLUE)
    capture(scene, fake, BLUE)
    assert clip.frame_duration == 4, "the clip grows with the take"
    assert integrate.find_clip() == clip and clip.tracking.tracks.get("puppet") == track, \
        "and keeps its tracking data"
    assert bpy.ops.stopmotion.track() == {'FINISHED'}


@test
def mixed_formats_cannot_be_a_clip():
    scene = fresh_scene()
    fake = connect_fake(scene)
    capture(scene, fake, RED)
    scene.sm_take.file_format = 'JPEG'
    capture(scene, fake, GREEN)
    clip, error = integrate.get_clip(scene)
    assert clip is None and "one format" in error


@test
def take_as_camera_background():
    scene = fresh_scene()
    fake = connect_fake(scene)
    capture(scene, fake, RED)
    bpy.data.objects.remove(scene.camera)
    assert scene.camera is None
    assert bpy.ops.stopmotion.camera_background() == {'FINISHED'}
    data = scene.camera.data
    assert data.show_background_images and len(data.background_images) == 1
    background = data.background_images[0]
    assert background.source == 'MOVIE_CLIP' and background.clip == integrate.find_clip()
    bpy.ops.stopmotion.camera_background()
    assert len(data.background_images) == 1, "pressing again does not add a second one"


def green_screen_frame():
    frame = solid((0, 255, 0))
    frame[16:32, 16:48, :3] = (230, 40, 30)  # the puppet
    return frame


def movie_pixel(movie, x, y, width=64, height=48):
    import subprocess
    data = subprocess.run(["ffmpeg", "-v", "error", "-i", movie, "-frames:v", "1", "-f", "rawvideo",
                           "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    offset = (y * width + x) * 3
    return tuple(data[offset:offset + 3])


@test
def keying_through_the_compositor():
    import tempfile
    scene = fresh_scene()
    fake = connect_fake(scene)
    for _frame in range(2):
        fake.show(green_screen_frame())
        bpy.ops.stopmotion.capture()
    scene.sm_integrate.background_color = (0.0, 0.0, 1.0)
    assert bpy.ops.stopmotion.compositor(setup='KEYING') == {'FINISHED'}
    group = scene.compositing_node_group
    assert group.name == integrate.GROUP_NAME and scene.render.use_compositing
    kinds = sorted(node.bl_idname for node in group.nodes)
    assert kinds == ["CompositorNodeAlphaOver", "CompositorNodeKeying", "CompositorNodeMovieClip",
                     "CompositorNodeRGB", "CompositorNodeViewer", "NodeGroupOutput"], kinds
    assert next(n for n in group.nodes if n.bl_idname == "CompositorNodeMovieClip").clip \
        == integrate.find_clip()
    assert scene.sm_export.through_compositor
    if not shutil.which("ffmpeg"):
        return
    movie = os.path.join(tempfile.mkdtemp(prefix="sm_test_take_"), "keyed.mp4")
    scene.sm_export.movie_path = movie
    scene.sm_export.quality = 'LOSSLESS'
    assert bpy.ops.stopmotion.render_movie() == {'FINISHED'}
    check_color(movie_pixel(movie, 32, 24), (230, 40, 30), "the puppet stays", tolerance=25)
    screen = movie_pixel(movie, 4, 4)
    assert screen[1] < 60 and screen[2] > 180, "the green screen became the blue background: %s" % (screen,)
    # pressing another setup rebuilds the same node tree
    bpy.ops.stopmotion.compositor(setup='PLATE')
    assert scene.compositing_node_group == group and len(group.nodes) == 3
    bpy.ops.stopmotion.compositor(setup='STABILIZE')
    assert any(node.bl_idname == "CompositorNodeStabilize" for node in group.nodes)
    # and without the compositor the movie is the plain take again
    scene.sm_export.through_compositor = False
    bpy.ops.stopmotion.render_movie()
    check_color(movie_pixel(movie, 4, 4), (0, 255, 0), "plain take", tolerance=25)


@test
def grease_pencil_drawing_over_the_take():
    import tempfile
    scene = fresh_scene()
    fake = connect_fake(scene)
    for _frame in range(2):
        capture(scene, fake, BLUE)
    for obj in list(scene.objects):  # keep only the camera of the default scene
        if obj.type != 'CAMERA':
            bpy.data.objects.remove(obj)
    assert bpy.ops.stopmotion.grease_pencil() == {'FINISHED'}
    drawing = bpy.data.objects[sketch.DRAWING_NAME]
    assert drawing.type == 'GREASEPENCIL' and drawing.parent == scene.camera
    assert tuple(drawing.location) == (0.0, 0.0, -5.0), "in front of the lens"
    assert scene.camera.data.background_images[0].clip == integrate.find_clip()
    assert bpy.context.view_layer.objects.active == drawing
    bpy.ops.stopmotion.grease_pencil()
    assert len([o for o in scene.objects if o.type == 'GREASEPENCIL']) == 1, "set up only once"

    # draw a fat horizontal line across the middle, on the first frame
    layer = drawing.data.layers[0]
    frame = layer.frames.new(1)
    frame.drawing.add_strokes([2])
    stroke = frame.drawing.strokes[0]
    stroke.points[0].position = (-3.0, 0.0, 0.0)
    stroke.points[1].position = (3.0, 0.0, 0.0)
    for point in stroke.points:
        point.radius = 0.4
    assert bpy.ops.stopmotion.compositor(setup='OVERLAY') == {'FINISHED'}
    assert scene.render.film_transparent
    if not shutil.which("ffmpeg"):
        return
    movie = os.path.join(tempfile.mkdtemp(prefix="sm_test_take_"), "drawn.mp4")
    scene.sm_export.movie_path = movie
    scene.sm_export.quality = 'LOSSLESS'
    try:
        bpy.ops.stopmotion.render_movie()
    except RuntimeError as error:
        print("        (render skipped: %s)" % str(error).strip()[:80])
        return
    check_color(movie_pixel(movie, 32, 4), BLUE, "the take shows where nothing is drawn", tolerance=25)
    line = movie_pixel(movie, 32, 24)
    assert max(line) < 60, "the drawn line is rendered over the take: %s" % (line,)


@test
def one_second_clip_from_25_images():
    """The whole way through without a camera: 25 images in, one second of film out."""
    import json
    import subprocess
    import tempfile
    from make_sample import make_sample
    scene = fresh_scene()
    source = tempfile.mkdtemp(prefix="sm_test_take_")
    made = make_sample(source, 25, 320, 180)
    assert len(made) == 25
    assert bpy.ops.stopmotion.import_images(directory=source) == {'FINISHED'}
    tk = scene.sm_take
    assert len(tk.frames) == 25 and scene.frame_end == 25
    assert (scene.render.resolution_x, scene.render.resolution_y) == (320, 180)
    # the ball travels to the right: its picture differs from frame to frame
    first, last = take.load_frame(take.frame_path(scene, tk.frames[0])), \
        take.load_frame(take.frame_path(scene, tk.frames[24]))
    orange = lambda a: np.argwhere((a[..., 0] > 200) & (a[..., 2] < 90))[:, 1].mean()
    assert orange(first) < 80 and orange(last) > 240, "imported in the right order"
    scene.render.fps = 25
    movie = os.path.join(tempfile.mkdtemp(prefix="sm_test_take_"), "bounce.mp4")
    scene.sm_export.movie_path = movie
    assert bpy.ops.stopmotion.render_movie() == {'FINISHED'}
    if not shutil.which("ffprobe"):
        return
    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
         "stream=width,height,nb_read_frames,r_frame_rate:format=duration", "-of", "json", movie],
        capture_output=True, text=True).stdout)
    stream = probe["streams"][0]
    assert int(stream["nb_read_frames"]) == 25 and stream["r_frame_rate"] == "25/1", stream
    assert (stream["width"], stream["height"]) == (320, 180), stream
    assert abs(float(probe["format"]["duration"]) - 1.0) < 0.05, probe["format"]


V4L2_OUTPUT = """
User Controls

                     brightness 0x00980900 (int)    : min=-64 max=64 step=1 default=0 value=12 flags=has-min-max
        white_balance_automatic 0x0098090c (bool)   : default=1 value=1
           power_line_frequency 0x00980918 (menu)   : min=0 max=2 default=2 value=1 (50 Hz)
				0: Disabled
				1: 50 Hz
				2: 60 Hz
      white_balance_temperature 0x0098091a (int)    : min=2800 max=6500 step=10 default=4600 value=4600 flags=inactive, has-min-max

Camera Controls

                  auto_exposure 0x009a0901 (menu)   : min=0 max=3 default=3 value=3 (Aperture Priority Mode)
				1: Manual Mode
				3: Aperture Priority Mode
         exposure_time_absolute 0x009a0902 (int)    : min=10 max=625 step=1 default=156 value=156 flags=inactive, has-min-max
                    some_button 0x009a0999 (button) : flags=write-only, execute-on-write
"""


@test
def camera_controls_are_parsed():
    found = {c["name"]: c for c in controls.parse_controls(V4L2_OUTPUT)}
    assert list(found) == ["brightness", "white_balance_automatic", "power_line_frequency",
                           "white_balance_temperature", "auto_exposure", "exposure_time_absolute"]
    brightness = found["brightness"]
    assert (brightness["kind"], brightness["min"], brightness["max"], brightness["value"],
            brightness["inactive"]) == ("int", -64, 64, 12, False)
    assert found["white_balance_automatic"]["kind"] == "bool"
    assert found["white_balance_automatic"]["value"] == 1
    assert found["white_balance_temperature"]["inactive"]
    assert found["power_line_frequency"]["menu"] == [(0, "Disabled"), (1, "50 Hz"), (2, "60 Hz")]
    assert found["auto_exposure"]["menu"] == [(1, "Manual Mode"), (3, "Aperture Priority Mode")]
    assert found["auto_exposure"]["value"] == 3


@test
def camera_controls_are_stored_and_restored():
    scene = fresh_scene()
    found = controls.parse_controls(V4L2_OUTPUT)
    assert controls.sync_controls(scene, found, restore=True) == [], "nothing stored yet"
    stored = scene.sm_controls
    assert stored["brightness"].value == 12 and stored["white_balance_automatic"].on
    assert stored["power_line_frequency"].choice == "1"
    assert stored["exposure_time_absolute"].inactive
    # the animator changed settings in an earlier session (no camera involved here)
    controls.rt.applying = True
    stored["brightness"].value = 30
    stored["auto_exposure"].choice = "1"
    stored["white_balance_automatic"].on = False
    controls.rt.applying = False
    # the camera comes back with its own values: the stored ones must be put back
    to_apply = controls.sync_controls(scene, controls.parse_controls(V4L2_OUTPUT), restore=True)
    assert sorted(to_apply) == [("auto_exposure", 1), ("brightness", 30),
                                ("white_balance_automatic", 0)], to_apply
    assert scene.sm_controls["brightness"].value == 30
    # without restore the camera wins
    controls.sync_controls(scene, controls.parse_controls(V4L2_OUTPUT), restore=False)
    assert scene.sm_controls["brightness"].value == 12


@test
def unregister_and_register_again():
    import stop_motion
    fresh_scene()
    stop_motion.unregister()
    assert not hasattr(bpy.types.Scene, "sm_take")
    stop_motion.register()
    assert hasattr(bpy.types.Scene, "sm_take")


run_sync()
