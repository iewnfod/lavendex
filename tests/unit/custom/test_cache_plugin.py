# SPDX-License-Identifier: AGPL-3.0-or-later
# pylint: disable=missing-module-docstring,disable=missing-class-docstring,invalid-name

import pickle

import flask

from searx.result_types import MainResult, Answer
from searx.results import ResultContainer

from searx.custom import cache_backend, cache_plugin
from searx.custom.cache_plugin import STATUS_HIT, STATUS_MISS, G_STATUS, G_KEY

from ._base import CustomTestEnv

# engine name registered in tests/unit/settings/test_settings.yml; each
# SearxTestCase.setUp() re-runs searx.search.initialize() which resets the
# metrics to the engines of that settings file.
TEST_ENGINE = 'dummy engine'


def make_search_mock(query="foo", engines=("ddg:general",), user_plugins=("hash_plugin",), **kwargs):
    """A light-weight SearchWithPlugins double (see also tests/unit/test_plugins.py)."""
    # pylint: disable=import-outside-toplevel
    from unittest import mock
    from searx.search.models import EngineRef, SearchQuery
    from searx.search import SearchWithPlugins

    enginerefs = [EngineRef(*e.split(":", 1)) for e in engines]
    sq = SearchQuery(
        query,
        enginerefs,
        lang=kwargs.pop("lang", "en-US"),
        safesearch=kwargs.pop("safesearch", 0),
        pageno=kwargs.pop("pageno", 1),
        time_range=kwargs.pop("time_range", None),
        timeout_limit=kwargs.pop("timeout_limit", None),
        external_bang=kwargs.pop("external_bang", None),
    )
    search = SearchWithPlugins.__new__(SearchWithPlugins)
    SearchWithPlugins.__bases__[0].__init__(search, sq)  # Search.__init__ (no Flask request needed)
    search.user_plugins = list(user_plugins)
    search.request = mock.Mock()
    return search


class TestCacheKey(CustomTestEnv):

    def test_same_input_same_key(self):
        a = make_search_mock("foo")
        b = make_search_mock("foo")
        self.assertEqual(cache_plugin.cache_key(a), cache_plugin.cache_key(b))

    def test_engine_set_changes_key(self):
        a = make_search_mock("foo", engines=("ddg:general",))
        b = make_search_mock("foo", engines=("ddg:general", "bing:general"))
        self.assertNotEqual(cache_plugin.cache_key(a), cache_plugin.cache_key(b))

    def test_engine_order_does_not_change_key(self):
        a = make_search_mock("foo", engines=("ddg:general", "bing:general"))
        b = make_search_mock("foo", engines=("bing:general", "ddg:general"))
        self.assertEqual(cache_plugin.cache_key(a), cache_plugin.cache_key(b))

    def test_query_lang_page_plugins_change_key(self):
        base = make_search_mock("foo")
        self.assertNotEqual(cache_plugin.cache_key(base), cache_plugin.cache_key(make_search_mock("bar")))
        self.assertNotEqual(cache_plugin.cache_key(base), cache_plugin.cache_key(make_search_mock("foo", lang="zh-CN")))
        self.assertNotEqual(cache_plugin.cache_key(base), cache_plugin.cache_key(make_search_mock("foo", pageno=2)))
        self.assertNotEqual(
            cache_plugin.cache_key(base), cache_plugin.cache_key(make_search_mock("foo", user_plugins=("x",)))
        )
        self.assertNotEqual(cache_plugin.cache_key(base), cache_plugin.cache_key(make_search_mock("foo", safesearch=2)))
        self.assertNotEqual(
            cache_plugin.cache_key(base), cache_plugin.cache_key(make_search_mock("foo", time_range="week"))
        )


class TestSnapshotRestore(CustomTestEnv):

    @staticmethod
    def filled_container() -> ResultContainer:
        container = ResultContainer()
        result = MainResult(
            template='default.html', title='T', content='C', url='https://example.com/a', engine=TEST_ENGINE
        )
        container.extend(TEST_ENGINE, [result])
        container.suggestions.add('foo bar')
        container.corrections.add('fooo')
        container.answers.add(Answer(answer='42', url='https://x', template='answer.html'))
        container.engine_data[TEST_ENGINE] = {'page-token': 'xyz'}
        container.paging = True
        return container

    def test_roundtrip(self):
        container = self.filled_container()
        payload = cache_plugin.snapshot_container(container)
        blob = pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL)

        restored = ResultContainer()
        self.assertTrue(cache_plugin.restore_container(restored, pickle.loads(blob)))

        self.assertEqual(len(restored.main_results_map), 1)
        self.assertEqual(restored.suggestions, {'foo bar'})
        self.assertEqual(restored.corrections, {'fooo'})
        self.assertEqual(len(restored.answers), 1)
        self.assertEqual(dict(restored.engine_data), {TEST_ENGINE: {'page-token': 'xyz'}})
        self.assertTrue(restored.paging)

        # close + ordering works on the restored container
        ordered = restored.get_ordered_results()
        self.assertEqual(len(ordered), 1)
        self.assertEqual(ordered[0].url, 'https://example.com/a')
        self.assertIsNotNone(ordered[0].score)

    def test_unresponsive_and_timings_are_not_cached(self):
        container = self.filled_container()
        payload = cache_plugin.snapshot_container(container)
        restored = ResultContainer()
        cache_plugin.restore_container(restored, payload)
        self.assertEqual(restored.unresponsive_engines, set())
        self.assertEqual(restored.timings, [])

    def test_restore_rejects_wrong_payload_version(self):
        restored = ResultContainer()
        self.assertFalse(cache_plugin.restore_container(restored, {"pv": 0}))
        self.assertFalse(cache_plugin.restore_container(restored, {"something": "else"}))
        self.assertFalse(cache_plugin.restore_container(restored, "not a dict"))


class TestPluginFlow(CustomTestEnv):

    def setUp(self) -> None:
        super().setUp()
        self.app = flask.Flask(__name__)
        self.app.secret_key = "test"
        self.plugin = object.__new__(cache_plugin.SXNGPlugin)  # pylint: disable=no-value-for-parameter
        self.plugin.init(self.app)
        self.backend = cache_backend.get_backend()
        self.assertIsNotNone(self.backend)

    def store_payload(self, search, container: ResultContainer) -> None:
        key = cache_plugin.cache_key(search)
        blob = pickle.dumps(cache_plugin.snapshot_container(container), protocol=pickle.HIGHEST_PROTOCOL)
        self.backend.set(key, blob, ttl=60)

    def test_pre_search_hit_returns_false_and_restores(self):
        search = make_search_mock("foo")
        self.store_payload(search, TestSnapshotRestore.filled_container())

        search2 = make_search_mock("foo")  # same key
        with self.app.test_request_context('/search?q=foo'):
            ret = self.plugin.pre_search(None, search2)
            self.assertFalse(ret)  # False = skip engine requests
            self.assertEqual(getattr(flask.g, G_STATUS), STATUS_HIT)
        self.assertEqual(len(search2.result_container.main_results_map), 1)

    def test_pre_search_miss_returns_true(self):
        with self.app.test_request_context('/search?q=foo'):
            ret = self.plugin.pre_search(None, make_search_mock("foo"))
            self.assertTrue(ret)
            self.assertEqual(getattr(flask.g, G_STATUS), STATUS_MISS)
            self.assertTrue(getattr(flask.g, G_KEY))

    def test_pre_search_bypass_for_external_bang_and_timeout(self):
        for kwargs in ({"external_bang": "ddg"}, {"timeout_limit": 2.0}):
            with self.app.test_request_context('/search'):
                self.assertTrue(self.plugin.pre_search(None, make_search_mock("foo", **kwargs)))

    def test_post_search_stores_on_miss(self):
        search = make_search_mock("foo")
        with self.app.test_request_context('/search?q=foo'):
            self.plugin.pre_search(None, search)  # sets MISS + key
            search.result_container.extend(
                TEST_ENGINE,
                [
                    MainResult(
                        template='default.html', title='T', content='C', url='https://example.com/a', engine=TEST_ENGINE
                    )
                ],
            )
            self.plugin.post_search(None, search)

        key = cache_plugin.cache_key(search)
        blob = self.backend.get(key)
        self.assertIsNotNone(blob)
        payload = pickle.loads(blob)
        self.assertEqual(len(payload["main_results"]), 1)

    def test_post_search_skips_oversize_payload(self):
        self.write_cfg("[cache]\nmax_value_bytes = 100")
        search = make_search_mock("foo")
        with self.app.test_request_context('/search?q=foo'):
            self.plugin.pre_search(None, search)
            results = [
                MainResult(
                    template='default.html',
                    title='T' * 500,
                    content='C' * 500,
                    url=f'https://example.com/{i}',
                    engine=TEST_ENGINE,
                )
                for i in range(20)
            ]
            search.result_container.extend(TEST_ENGINE, results)
            self.plugin.post_search(None, search)
        self.assertIsNone(self.backend.get(cache_plugin.cache_key(search)))

    def test_cache_hit_serves_json_same_results(self):
        """End-to-end: a hit reproduces the same result list."""
        search = make_search_mock("foo")
        self.store_payload(search, TestSnapshotRestore.filled_container())

        search2 = make_search_mock("foo")
        with self.app.test_request_context('/search?q=foo'):
            self.plugin.pre_search(None, search2)
            ordered = search2.result_container.get_ordered_results()
        self.assertEqual(len(ordered), 1)
        self.assertEqual(ordered[0].title, 'T')

    def test_disabled_plugin_is_a_noop(self):
        self.write_cfg("[cache]\nenabled = false")
        search = make_search_mock("foo")
        self.store_payload(search, TestSnapshotRestore.filled_container())
        with self.app.test_request_context('/search?q=foo'):
            # no backend -> not cacheable path
            self.assertTrue(self.plugin.pre_search(None, make_search_mock("foo")))
            self.plugin.post_search(None, make_search_mock("foo"))
