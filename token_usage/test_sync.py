"""Exercise the real merge, SVG and publish code against a disposable local repo."""
import concurrent.futures
import json
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET

import publish
from merge import combined, update, reconcile, checked
from collect import include, when
from render import render


def git(cwd, *args):
    return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null",
                                    "-c", "commit.gpgSign=false", *args], cwd=cwd,
                                   text=True, stderr=subprocess.PIPE).strip()


def write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


class TestSync(unittest.TestCase):
    def test_snake_only_eats_active_days(self):
        daily = {"2027-12-31": {"OpenAI": 15}, "2028-01-01": {"Cursor": 4},
                 "2028-02-29": {"OpenAI": 8}, "2028-03-01": {"Cursor": 0},
                 "2028-12-31": {"DeepSeek": 32}}
        with tempfile.TemporaryDirectory() as root:
            repo = Path(root)
            (repo/"README.md").write_text('## Token Usage\n\n<picture>\n'
                '<source srcset="assets/token-usage-2027-dark.svg">\n'
                '<img src="assets/token-usage-2027-light.svg">\n</picture>\n')
            render(repo, daily)
            for year, days, active in ((2027, 365, 1), (2028, 366, 3)):
                for theme in ("light", "dark"):
                    with self.subTest(year=year, theme=theme):
                        heatmap = ET.parse(repo/"assets"/f"token-activity-{year}-{theme}.svg")
                        snake = ET.parse(repo/"assets"/f"token-usage-{year}-{theme}.svg")
                        grid = {(r.get("x"), r.get("y")): r for r in heatmap.findall(".//{*}rect")
                                if float(r.get("width")) == 13}
                        self.assertEqual(len(grid), days)
                        eaten = []
                        gray = next(r.get("fill") for r in grid.values()
                                    if r.find("{*}title") is None)
                        for r in snake.findall(".//{*}rect"):
                            key = (r.get("x"), r.get("y"))
                            if key not in grid:
                                continue
                            original = grid.pop(key)
                            self.assertEqual(r.get("fill"), original.get("fill"))
                            names = re.findall(r"\be\d+\b", r.get("class", ""))
                            self.assertEqual(len(names), int(original.find("{*}title") is not None))
                            eaten.extend(names)
                            if not names:
                                self.assertEqual(r.get("fill"), gray)
                                self.assertFalse(r.get("class"))
                                self.assertFalse(r.get("style"))
                        self.assertFalse(grid)
                        self.assertCountEqual(eaten, [f"e{i}" for i in range(active)])
                        css = snake.findtext(".//{*}style")
                        frames = re.findall(r"@keyframes\s+(e\d+)\{(.*?\})\}", css)
                        self.assertCountEqual([name for name, _ in frames], eaten)
                        for name, rules in frames:
                            self.assertIn(f".{name}{{animation-name:{name}}}", css)
                            self.assertNotRegex(rules, r"opacity|transparent")
                            self.assertIn("100%{fill:" + gray + "}", rules)
                        duration = int(re.search(r"animation-duration:(\d+)ms", css)[1])
                        first = float(re.search(r"@keyframes e0\{0%,([\d.]+)%", css)[1])
                        self.assertLessEqual(duration * first / 100, 200)

    def test_snapshot(self):
        d = "2026-12-11"
        first = {d: {"codex": {"OpenAI": 9}, "dsh": {"DeepSeek": 8}}}
        self.assertEqual(reconcile(first, first), first)
        self.assertEqual(reconcile(first, {d: {"codex": {"OpenAI": 6}}}), first)
        for bad in ({"prompt": 10}, {"OpenAI": "private"}, {"OpenAI": -2}):
            with self.assertRaises(ValueError):
                checked({d: {"codex": bad}})
        self.assertFalse(include("macbook","2026-11-20","codex","OpenAI",when("2026-11-20")))
        self.assertFalse(include("mac-mini","2026-11-25","claude","Anthropic",when("2026-11-24T17:00:00Z")))
        self.assertTrue(include("mac-mini","2026-11-25","claude","Anthropic",when("2026-11-24T18:00:00Z")))

    def test_simultaneous_push(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            seed = root/"seed"
            bare = root/"remote.git"
            git(root, "init", "-q", "-b", "main", str(seed))
            git(root, "init", "-q", "--bare", "-b", "main", str(bare))
            (seed/"assets").mkdir()
            (seed/"data").mkdir()
            write(seed/"data/history.json", {"2026-11-25": {"Anthropic": 15}})
            (seed/"README.md").write_text('## Token Usage\n\n<picture>\n'
                '<source srcset="assets/token-usage-2026-dark.svg">\n'
                '<img src="assets/token-usage-2026-light.svg">\n</picture>\n\n## Keep\nuntouched\n')
            git(seed, "add", "README.md", "data/history.json")
            git(seed, "-c", "user.name=Test", "-c","user.email=test@example.com",
                "commit", "-qm", "seed")
            git(seed,"push",str(bare),"main")
            day = "2027-01-01"
            snapshots = {
                "macbook": {day: {"codex": {"OpenAI": 12}, "cursor-account": {"Cursor": 10}}},
                "mac-mini": {day: {"codex": {"OpenAI": 9}, "cursor-account": {"Cursor": 10},
                                   "cursor-local": {"Cursor": 4}}},
            }
            fence = threading.Barrier(2, timeout=20)
            calls = dict.fromkeys(snapshots, 0)

            def overlap(repo, device, snapshot):
                paths = update(repo, device, snapshot)
                calls[device] += 1
                if calls[device] == 1:
                    fence.wait()
                return paths

            def submit(device):
                return publish.publish(device, snapshots[device], remote=bare)

            publish.update = overlap
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    commits = list(pool.map(submit, snapshots))
            finally:
                publish.update = update
            self.assertEqual(sorted(calls.values()), [1, 2])
            self.assertEqual(len(set(commits)), 2)
            self.assertEqual(submit("mac-mini"), git(bare, "rev-parse", "main"))
            self.assertEqual(git(bare,"rev-list","--count","main"), "3")
            target = root/"result"
            git(root, "clone", "-q", str(bare), str(target))
            for key, value in snapshots.items():
                self.assertEqual(json.loads((target/"data"/(key+".json")).read_text()), value)
            result = combined(target)
            self.assertEqual(result[day], {"OpenAI": 21, "Cursor": 10})
            self.assertEqual(result["2026-11-25"], {"Anthropic": 15})
            self.assertIn("## Keep\nuntouched", (target/"README.md").read_text())
            self.assertEqual(render(target, result), [])
            svg = ET.parse(target/"assets/token-usage-2027-dark.svg")
            self.assertEqual([t.text for t in svg.findall(".//{*}title")], [day+": 31 tokens"])


if __name__ == "__main__":
    unittest.main()
