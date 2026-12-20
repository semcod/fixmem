import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fixmem import analysis, audit, literals


class WriteDestinationTests(unittest.TestCase):
    def test_js_arguments_literals_and_comments(self):
        text = """
const base = 'runtime';
fs.copyFileSync('input.dat', path.join(base, 'out.dat'));
fs.promises.rename(source, 'results/artifact');
fs.mkdirSync(\x60${base}/custom-vectors\x60);
fs.writeFile('state/data', 'node_modules');
console.log("fs.writeFile('log', 'build')");
// fs.mkdir('comment');
/* note
fs.mkdir('ignored')
*/
other.mkdir('unsupported');
fs.copyFile(variable, unknown);
fs.writeFile(getOutput(), 'wrong');
fs.writeFile('part' + unknown, 'bad');
"""
        self.assertEqual(list(literals.javascript_writes(text)), [
            (3, "copyFile", "runtime/out.dat"), (4, "rename", "results/artifact"),
            (5, "mkdir", "runtime/custom-vectors"), (6, "writeFile", "state/data"),
        ])

    def test_shell_variables_modes_and_redirects(self):
        text = """
BASE=runtime
mkdir -p -m 0700 "$BASE/test-index"
cp -r input "$BASE/copy"
mv one two output
cp -t target source
touch -r reference timestamp
printf '%s' '.pytest_cache' > "custom result"
cat < file >> log
cp missing
echo "$SECRET" > "$UNKNOWN"
touch "$(echo invalid)"
cd subdir
mkdir wrong-root
"""
        with patch.dict(os.environ, SECRET="private", UNKNOWN="forbidden"):
            self.assertEqual(list(literals.shell_writes(text)), [
                (3, "mkdir", "runtime/test-index"), (4, "cp", "runtime/copy"), (5, "mv", "output"),
                (6, "cp", "target"), (7, "touch", "timestamp"),
                (8, "redirect", "custom result"), (9, "redirect", "log"),
            ])

    def test_python_open_and_copy_use_actual_destinations(self):
        rows = analysis._analyze_python("ops.py", """
import os, shutil
os.open('input', os.O_RDONLY)
os.open('output', os.O_WRONLY | os.O_CREAT)
os.open(path='log', flags=os.O_RDWR)
open('read', 'rb')
shutil.copy2('source', dst='result')
shutil.move(src='old', dst='new')
application.rename('src', 'unrelated')
d = 'not-a-path'.replace('x', 'build')
open(path, 'w')
open('.env.dev', 'w')
""")
        self.assertEqual([row["path"] for row in rows], ["output", "log", "result", "new"])

    def test_make_recipe_evidence_is_conditional_and_never_executed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "Makefile").write_text(
                "BASE := runtime\n"
                "OUT := $(BASE)/vectors\n"
                ".PHONY: build\n"
                "build: inputs\n"
                "\t@mkdir -p $(OUT)\n"
                "\t@touch not-actually-run\n"
                "\t@cp src runtime/other\n"
                "\t@touch $(shell echo forbidden)\n"
                "cache.bin: source\n"
                "\tcat source > $@\n"
            )
            (root / "runtime/vectors").mkdir(parents=True)
            (root / "runtime/other").touch()
            (root / "cache.bin").touch()
            report = analysis.analyze_project(root)
            found = {row["path"]: row for row in report["findings"]}
            self.assertEqual(set(found), {"runtime/vectors", "runtime/other", "cache.bin", "not-actually-run"})
            self.assertEqual(found["runtime/vectors"]["evidence"]["line"], 5)
            self.assertEqual(found["cache.bin"]["evidence"]["operation"], "redirect")
            candidates = {row["path"]: row for row in audit.audit_project(root, analyze=True)["discovered"]}
            self.assertTrue(candidates["runtime/vectors"]["evidenceOnly"])
            self.assertEqual(candidates["runtime/other"]["cleanup"], "never")
            self.assertFalse((root / "not-actually-run").exists())
            self.assertFalse((root / "forbidden").exists())
