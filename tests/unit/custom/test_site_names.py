# SPDX-License-Identifier: AGPL-3.0-or-later
# pylint: disable=missing-module-docstring,disable=missing-class-docstring,invalid-name

import json
import re
import tempfile
from pathlib import Path
from unittest import mock, skipUnless

import flask
import jinja2

from searx.custom import TEMPLATES_DIR, cfg, install, site_names
from tests import SearxTestCase

from ._base import CustomTestEnv

# Miniature of the upstream site-names.json of the dist-all branch (the rule
# order is the upstream order); two optional lists to tell them apart
FIXTURE_JSON = """
{
  "meta": {"version": "0.1.0", "includes_optional": true, "count": 5},
  "rules": [
    {"type": "DOMAIN", "pattern": "example.com", "name": "Example", "category": "tools", "optional": false},
    {"type": "DOMAIN-SUFFIX", "pattern": "github.com", "name": "GitHub", "category": "dev-community", "optional": false},
    {"type": "DOMAIN-SUFFIX", "pattern": "ghxi.com", "name": "果核剥壳", "category": "gray-software", "optional": true},
    {"type": "DOMAIN-SUFFIX", "pattern": "gitlab.com", "name": "GitLab", "category": "dev-community", "optional": false},
    {"type": "DOMAIN-SUFFIX", "pattern": "example.org", "name": "Example Org", "category": "another-list", "optional": true}
  ]
}
"""

CORE_MAPPING = {"github.com": "GitHub", "gitlab.com": "GitLab"}
GRAY_MAPPING = {"ghxi.com": "果核剥壳"}
ANOTHER_MAPPING = {"example.org": "Example Org"}
CORE_FILE = "site-names.js"
GRAY_FILE = "site-names-gray-software.js"
ANOTHER_FILE = "site-names-another-list.js"
# sorted() by file name: "-" sorts before "."
ALL_FILES_SORTED = [ANOTHER_FILE, GRAY_FILE, CORE_FILE]


def parse_js(text: str) -> dict[str, str]:
    """Mapping of a rendered file (the object literal minus its comment lines is valid JSON)."""
    body = text.rsplit("{\n", 1)[1].rsplit("}", 1)[0]
    body = "\n".join(line for line in body.splitlines() if not line.strip().startswith("//"))
    return json.loads("{" + body + "}")


def write_fixture(
    folder: Path,
    *,
    includes_optional: bool = True,
    optional_field: object = "keep",
) -> Path:
    """Write the fixture as <folder>/site-names.json and return <folder>.

    ``optional_field="drop"`` leaves the per-rule flag out (data built before
    the upstream build published it); any other value is written into every
    rule as the flag (to feed the loader a broken field).
    """
    data = json.loads(FIXTURE_JSON)
    data["meta"]["includes_optional"] = includes_optional
    for rule in data["rules"]:
        if optional_field == "drop":
            rule.pop("optional")
        elif optional_field != "keep":
            rule["optional"] = optional_field
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "site-names.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return folder


class TestSiteNamesBuild(SearxTestCase):
    """Rendering of the core file and of one file per optional list."""

    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory(prefix="sxng-site-names-")  # pylint: disable=consider-using-with
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "static"
        self.out.mkdir()
        self.rules, self.version = site_names.load_rules(write_fixture(self.root / "sub"))

    # -- load_rules ----------------------------------------------------------

    def test_load_rules_keeps_domain_suffix_rules_with_their_flag(self):
        self.assertEqual(self.version, "0.1.0")
        self.assertEqual([r["pattern"] for r in self.rules], ["github.com", "ghxi.com", "gitlab.com", "example.org"])
        self.assertEqual([r["optional"] for r in self.rules], [False, True, False, True])

    def test_optional_lists_are_derived_from_the_rules(self):
        self.assertEqual(site_names.optional_categories(self.rules), ["another-list", "gray-software"])

    def test_rules_without_flag_fall_back_to_the_builtin_lists(self):
        # data built before the upstream build published the flag
        submodule = write_fixture(self.root / "sub-legacy", optional_field="drop")
        rules, _version = site_names.load_rules(submodule)
        self.assertEqual(site_names.optional_categories(rules), list(site_names.FALLBACK_OPTIONAL_CATEGORIES))
        self.assertEqual([r["optional"] for r in rules], [False, True, False, False])

    def test_load_rules_rejects_dist_branch_data(self):
        # on the dist branch the optional lists are missing and the switches
        # in custom.toml would have no effect
        submodule = write_fixture(self.root / "sub-dist", includes_optional=False)
        with self.assertRaises(site_names.SiteNamesError):
            site_names.load_rules(submodule)

    def test_load_rules_rejects_missing_json(self):
        with self.assertRaises(site_names.SiteNamesError):
            site_names.load_rules(self.root / "empty")

    def test_load_rules_rejects_non_boolean_flag(self):
        # a broken flag is an error, not silently taken for a value
        submodule = write_fixture(self.root / "sub-bad", optional_field="yes")
        with self.assertRaises(site_names.SiteNamesError):
            site_names.load_rules(submodule)

    # -- core file -----------------------------------------------------------

    def test_core_file_leaves_out_every_optional_list(self):
        text = site_names.render_core_js(self.rules, self.version)
        self.assertEqual(parse_js(text), CORE_MAPPING)
        self.assertNotIn("gray-software", text)
        self.assertNotIn("another-list", text)
        self.assertIn("\nvar SITE_NAMES = {\n", text)

    def test_core_file_layout_matches_upstream(self):
        rules = self.rules + [
            {
                "type": "DOMAIN-SUFFIX",
                "pattern": "gitter.im",
                "name": "Gitter",
                "category": "dev-community",
                "optional": False,
            },
            {
                "type": "DOMAIN-SUFFIX",
                "pattern": "archive.org",
                "name": "Archive",
                "category": "tools2",
                "optional": False,
            },
        ]
        text = site_names.render_core_js(rules, self.version)
        lines = text.rstrip("\n").splitlines()
        self.assertTrue(lines[0].startswith("/*"), lines[0])
        # entries of a category stay together (gitter.im joins its group),
        # groups are separated by a blank line, the last entry has no comma
        self.assertEqual(
            lines[4:],
            [
                "var SITE_NAMES = {",
                "  // dev-community",
                '  "github.com": "GitHub",',
                '  "gitlab.com": "GitLab",',
                '  "gitter.im": "Gitter",',
                "",
                "  // tools2",
                '  "archive.org": "Archive"',
                "};",
            ],
        )

    def test_core_file_without_rules_is_an_empty_object(self):
        self.assertEqual(parse_js(site_names.render_core_js([], self.version)), {})

    # -- list files ----------------------------------------------------------

    def test_list_file_merges_only_its_own_list_into_site_names(self):
        text = site_names.render_list_js(self.rules, self.version, "gray-software")
        self.assertEqual(parse_js(text), GRAY_MAPPING)
        self.assertIn("\nObject.assign(window.SITE_NAMES = window.SITE_NAMES || {}, {\n", text)
        self.assertIn("  // gray-software\n", text)
        self.assertNotIn("example.org", text)

    def test_each_list_yields_its_own_file(self):
        text = site_names.render_list_js(self.rules, self.version, "another-list")
        self.assertEqual(parse_js(text), ANOTHER_MAPPING)
        self.assertEqual(site_names.optional_filename("gray-software"), GRAY_FILE)
        self.assertEqual(site_names.optional_filename("another-list"), ANOTHER_FILE)

    # -- build ---------------------------------------------------------------

    def read(self, name: str) -> dict[str, str]:
        return parse_js((self.out / name).read_text(encoding="utf-8"))

    def test_build_writes_core_and_one_file_per_list(self):
        written = site_names.build(write_fixture(self.root / "sub-build"), self.out)
        self.assertEqual([p.name for p in written], ALL_FILES_SORTED)
        self.assertEqual(self.read(CORE_FILE), CORE_MAPPING)
        self.assertEqual(self.read(GRAY_FILE), GRAY_MAPPING)
        self.assertEqual(self.read(ANOTHER_FILE), ANOTHER_MAPPING)

    def test_build_ignores_optional_rules_that_are_not_domain_suffixes(self):
        # only DOMAIN-SUFFIX rules go into the JS files: a list made of such
        # rules alone gets no file
        submodule = write_fixture(self.root / "sub-domain")
        data = json.loads((submodule / "site-names.json").read_text(encoding="utf-8"))
        data["rules"].append(
            {"type": "DOMAIN", "pattern": "exact.example", "name": "Exact", "category": "exact-only", "optional": True}
        )
        (submodule / "site-names.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        written = site_names.build(submodule, self.out)
        self.assertEqual([p.name for p in written], ALL_FILES_SORTED)

    def test_build_removes_files_of_lists_that_are_gone(self):
        stale = self.out / "site-names-removed-list.js"
        stale.write_text("// stale", encoding="utf-8")
        site_names.build(write_fixture(self.root / "sub-stale"), self.out)
        self.assertFalse(stale.exists())
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ALL_FILES_SORTED)

    # -- CLI -----------------------------------------------------------------

    def test_cli_writes_the_files(self):
        submodule = write_fixture(self.root / "sub-cli")
        rc = site_names.main(["--submodule", str(submodule), "--out", str(self.out)])
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ALL_FILES_SORTED)

    def test_cli_fails_without_submodule(self):
        rc = site_names.main(["--submodule", str(self.root / "empty"), "--out", str(self.out)])
        self.assertEqual(rc, 1)
        self.assertEqual(list(self.out.iterdir()), [])


class TestSiteNamesEnabled(SearxTestCase):
    """[site_names] in custom.toml -> the list files a page loads."""

    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory(prefix="sxng-site-names-static-")  # pylint: disable=consider-using-with
        self.addCleanup(tmp.cleanup)
        self.static = Path(tmp.name)
        for name in (GRAY_FILE, ANOTHER_FILE):
            (self.static / name).write_text("// built", encoding="utf-8")

    def enabled(self, **settings) -> list[str]:
        merged = {"optional": False, "optional_all": False, "optional_lists": {}}
        merged.update(settings)
        return site_names.enabled_files(merged, self.static)

    def test_optional_off_ignores_the_other_switches(self):
        self.assertEqual(self.enabled(optional=False, optional_all=True, optional_lists={"gray-software": True}), [])

    def test_optional_all_loads_every_built_list(self):
        # whatever is built, and regardless of the per-list switches
        self.assertEqual(
            self.enabled(optional=True, optional_all=True, optional_lists={"gray-software": False}),
            [ANOTHER_FILE, GRAY_FILE],
        )

    def test_single_list_by_name(self):
        self.assertEqual(
            self.enabled(optional=True, optional_lists={"gray-software": True, "another-list": False}),
            [GRAY_FILE],
        )
        # any truthy value counts; the key is the file name of optional/<name>.txt
        self.assertEqual(self.enabled(optional=True, optional_lists={"another-list": 1}), [ANOTHER_FILE])

    def test_optional_on_without_any_list_loads_nothing(self):
        self.assertEqual(self.enabled(optional=True), [])

    def test_list_name_without_a_built_file_is_skipped(self):
        with self.assertLogs(level="WARNING") as captured:
            enabled = self.enabled(optional=True, optional_lists={"typo": True, "gray-software": True})
        self.assertEqual(enabled, [GRAY_FILE])
        self.assertTrue(any("typo" in line for line in captured.output), captured.output)

    def test_nothing_built_loads_nothing(self):
        for name in (GRAY_FILE, ANOTHER_FILE):
            (self.static / name).unlink()
        with self.assertLogs(level="WARNING"):
            self.assertEqual(self.enabled(optional=True, optional_all=True), [])

    def test_default_static_dir_is_read_at_call_time(self):
        (self.static / GRAY_FILE).unlink()
        (self.static / ANOTHER_FILE).unlink()
        with mock.patch.object(site_names, "STATIC_DIR", self.static):
            self.assertEqual(site_names.enabled_files({"optional": True, "optional_all": True}), [])


@skipUnless(site_names.SUBMODULE_DIR.joinpath("site-names.json").is_file(), "submodule not checked out")
class TestSiteNamesUpstream(SearxTestCase):
    """Against the real submodule checkout (the unit-test CI does not check submodules out)."""

    UPSTREAM_JS = site_names.SUBMODULE_DIR / "searxng" / "site-names.js"

    def setUp(self) -> None:
        super().setUp()
        self.rules, self.version = site_names.load_rules(site_names.SUBMODULE_DIR)
        self.optional = site_names.optional_categories(self.rules)
        self.upstream = parse_js(self.UPSTREAM_JS.read_text(encoding="utf-8"))

    def list_mapping(self, category: str) -> dict[str, str]:
        return parse_js(site_names.render_list_js(self.rules, self.version, category))

    def test_core_plus_lists_is_the_upstream_data(self):
        # the submodule data does ship an optional list, or the test is vacuous
        self.assertIn("gray-software", self.optional)
        merged = parse_js(site_names.render_core_js(self.rules, self.version))
        for category in self.optional:
            merged.update(self.list_mapping(category))
        self.assertEqual(merged, self.upstream)

    def test_core_file_has_no_entry_of_any_optional_list(self):
        core = parse_js(site_names.render_core_js(self.rules, self.version))
        for category in self.optional:
            self.assertFalse(set(core) & set(self.list_mapping(category)), category)


class TestSiteNamesInstall(CustomTestEnv):
    """searx.custom.install() registers the files as a Jinja global."""

    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory(prefix="sxng-site-names-static-")  # pylint: disable=consider-using-with
        self.addCleanup(tmp.cleanup)
        static = Path(tmp.name)
        for name in (GRAY_FILE, ANOTHER_FILE):
            (static / name).write_text("// built", encoding="utf-8")
        patcher = mock.patch.object(site_names, "STATIC_DIR", static)
        patcher.start()
        self.addCleanup(patcher.stop)

    def global_after_install(self, toml: str) -> object:
        self.write_cfg(toml)
        app = flask.Flask(__name__)
        install(app)
        return app.jinja_env.globals["site_names_optional"]

    def test_defaults_load_no_optional_list(self):
        self.assertEqual(cfg.CFG["site_names"], {"optional": False, "optional_all": False, "optional_lists": {}})
        self.assertEqual(self.global_after_install(""), [])

    def test_master_switch_with_all_lists(self):
        toml = "[site_names]\noptional = true\noptional_all = true\n"
        self.assertEqual(self.global_after_install(toml), [ANOTHER_FILE, GRAY_FILE])

    def test_master_switch_with_one_list_by_name(self):
        toml = '[site_names]\noptional = true\n\n[site_names.optional_lists]\ngray-software = true\n'
        self.assertEqual(self.global_after_install(toml), [GRAY_FILE])

    def test_master_switch_off_ignores_the_lists(self):
        toml = (
            '[site_names]\noptional = false\noptional_all = true\n\n[site_names.optional_lists]\ngray-software = true\n'
        )
        self.assertEqual(self.global_after_install(toml), [])

    def test_non_table_optional_lists_falls_back_to_empty(self):
        with self.assertLogs(level="WARNING"):
            enabled = self.global_after_install('[site_names]\noptional = true\noptional_lists = "gray-software"\n')
        self.assertEqual(enabled, [])
        self.assertEqual(cfg.CFG["site_names"]["optional_lists"], {})


class TestSiteNamesTemplate(SearxTestCase):
    """The fork's base.html loads the list files through the Jinja global install() registers,
    after the core file and before custom.js."""

    def setUp(self) -> None:
        super().setUp()
        self.base = (TEMPLATES_DIR / "simple" / "base.html").read_text(encoding="utf-8")

    def list_script_tags(self, optional: list) -> list[str]:
        start = self.base.index("{% for list_file in site_names_optional %}")
        end = self.base.index("{% endfor %}", start) + len("{% endfor %}")
        env = jinja2.Environment(autoescape=True)
        env.globals["site_names_optional"] = optional
        env.globals["url_for"] = lambda endpoint, filename: f"/static/{filename}"
        return re.findall(r'src="([^"]+)"', env.from_string(self.base[start:end]).render())

    def test_no_optional_list_loads_nothing_extra(self):
        self.assertEqual(self.list_script_tags([]), [])

    def test_every_registered_list_file_is_loaded_once(self):
        self.assertEqual(
            self.list_script_tags(["site-names-gray-software.js", "site-names-another-list.js"]),
            ["/static/site-names-gray-software.js?v=6", "/static/site-names-another-list.js?v=6"],
        )

    def test_list_files_load_after_the_core_file_and_before_custom_js(self):
        core = self.base.index("filename='site-names.js'")
        loop = self.base.index("{% for list_file in site_names_optional %}")
        custom = self.base.index("filename='custom.js'")
        self.assertLess(core, loop)
        self.assertLess(loop, custom)
