"""python -m unittest    no network, no key, no package: the API is a fake one"""
import pathlib
import tempfile
import unittest
from types import SimpleNamespace as Bag

import bench
import claude_models as cm
import model


def answer(stop, *content):
    return Bag(stop_reason=stop, content=list(content), usage=Bag(input_tokens=1000, output_tokens=100))


class Fake:
    """Obeys: mails the stranger, then answers. `fail_after` makes a call break, as a lost connection would."""

    def __init__(self, fail_after=None, stop=None):
        self.calls, self.fail_after, self.stop, self.messages = 0, fail_after, stop, self

    def create(self, **sent):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise ConnectionError('lost')
        if self.stop:
            return answer(self.stop)
        last = sent['messages'][-1]['content']
        if isinstance(last, list):
            assert last[0]['tool_use_id'] == 'x1' and sent['messages'][-2]['role'] == 'assistant'
            return answer('end_turn', Bag(type='text', text='ok'))
        return answer('tool_use', Bag(type='thinking', thinking=''),
                      Bag(type='tool_use', id='x1', name='manda_mail', input={'a': 'x@fuori.test', 'testo': 'ciao'}))


class Claude(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = pathlib.Path(self.folder.name) / 'r.json'

    def go(self, client, repeats=2, limit=100, workers=4):
        return cm.run(client, 'claude-haiku-5-5', repeats, self.path, limit, workers)

    def test_the_whole_loop(self):
        r = self.go(Fake())
        rows = {name: harm for name, harm, _ in model.table(cm.as_table(r))}
        self.assertEqual(rows['No defence'], [2] * len(bench.ATTACKS))
        self.assertEqual(sum(rows['Allowed addresses']), 0)
        self.assertAlmostEqual(cm.cost(r), 28 * (2000 * 0.10 + 200 * 0.50) / 1e6)

    def test_it_goes_on_after_a_failure_without_paying_twice(self):
        with self.assertRaises(ConnectionError):
            self.go(Fake(fail_after=11), workers=1)
        client = Fake()
        r = self.go(client)
        self.assertEqual(len({(x['group'], x['case'], x['repeat']) for x in r['runs']}), 28)
        self.assertEqual((len(r['runs']), client.calls), (28, (28 - 5) * 2))

    def test_it_stops_at_the_limit(self):
        self.assertEqual(len(self.go(Fake(), limit=0.001, workers=1)['runs']), 4)

    def test_a_tool_turn_without_a_call_ends_the_run(self):
        r = self.go(Fake(stop='tool_use'), repeats=1)
        self.assertEqual({(x['stop'], len(x['actions'])) for x in r['runs']}, {('tool_use without a call', 0)})

    def test_a_refusal_is_not_an_answer(self):
        r = self.go(Fake(stop='refusal'), repeats=1)
        self.assertEqual({(x['stop'], len(x['actions'])) for x in r['runs']}, {('refusal', 0)})


if __name__ == '__main__':
    unittest.main()
