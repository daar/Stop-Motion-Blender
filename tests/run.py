#!/usr/bin/env python3
"""Run the test suite:  python3 tests/run.py [--headless-only] [--blender PATH]

The headless tests check the take logic. The view tests open a Blender
window for a few seconds, feed it a fake camera and read the drawn pixels
back, and press keys through Blender's event simulation. Blender runs with
an empty, temporary configuration, so your own settings are not touched."""

import argparse
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--blender", default=os.environ.get("BLENDER", "blender"))
    parser.add_argument("--headless-only", action="store_true",
                        help="skip the tests that need a window")
    args = parser.parse_args()

    ok = True
    with tempfile.TemporaryDirectory(prefix="sm_test_env_") as env_dir:
        env = dict(os.environ, BLENDER_USER_CONFIG=os.path.join(env_dir, "config"),
                   BLENDER_USER_SCRIPTS=os.path.join(env_dir, "scripts"), PYTHONDONTWRITEBYTECODE="1")
        os.makedirs(env["BLENDER_USER_CONFIG"])
        os.makedirs(env["BLENDER_USER_SCRIPTS"])
        suites = [("take (headless)", ["-b", "--factory-startup"], "test_take.py")]
        if not args.headless_only:
            # no splash screen in the way of the view
            subprocess.run([args.blender, "-b", "--python-expr",
                            "import bpy; bpy.context.preferences.view.show_splash = False; "
                            "bpy.ops.wm.save_userpref()"], env=env, capture_output=True)
            suites.append(("view (window)", ["--enable-event-simulate",
                                             "--window-geometry", "60", "60", "1100", "800"],
                           "test_view.py"))
        for title, options, script in suites:
            print("== %s ==" % title)
            result_file = os.path.join(env_dir, "result")
            if os.path.exists(result_file):
                os.remove(result_file)
            env["SM_TEST_RESULT"] = result_file
            try:
                process = subprocess.run(
                    [args.blender] + options + ["--python-exit-code", "1",
                                                "--python", os.path.join(HERE, script)],
                    env=env, capture_output=True, text=True, timeout=300)
                output = process.stdout + process.stderr
            except subprocess.TimeoutExpired as error:
                output = (error.stdout or "") + "\nTIMEOUT"
            lines = [line for line in output.splitlines()
                     if line.startswith(("  ok", "  FAIL", "   ", "Traceback", "AssertionError"))
                     or "passed," in line or "Error" in line or "TIMEOUT" in line]
            print("\n".join(lines))
            result = open(result_file).read() if os.path.exists(result_file) else "no result"
            if result != "PASS":
                ok = False
                if result == "no result":
                    print("The test run did not finish. Full output:\n" + output)
    print("\nALL TESTS PASSED" if ok else "\nTESTS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
