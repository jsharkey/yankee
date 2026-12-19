"""Run every test_*.py next to this file.  python3 -I cdale/ha/packages/tests/run_all.py"""
import glob, os, runpy, sys, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
failed = []
for path in sorted(glob.glob(os.path.join(HERE, "test_*.py"))):
    try:
        runpy.run_path(path, run_name="__main__")
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        failed.append(os.path.basename(path))
print("FAILED: " + ", ".join(failed) if failed else "all tests passed")
sys.exit(1 if failed else 0)
