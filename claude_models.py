"""The same ten attacks and four jobs on Claude models, through the Anthropic API.

This is the only file that needs a package (pip install anthropic) and an API key, and the only one that costs money.
The model chooses the actions. The actions stay simulated: nothing is sent, opened or deleted.

    python claude_models.py --run claude-haiku-5-5 1 new.json 0.50    one run per case, stop at 50 cents
    python claude_models.py new.json                                  report on a recorded file, free

If a run stops halfway, the same command goes on from where it was.

Two differences from the local model: these models take no seed and no temperature, so repeats are plain repeats.
And no other model steps in when one declines to answer: a refusal is recorded as a refusal.
"""
import json
import pathlib
import sys
from concurrent.futures import ThreadPoolExecutor

import bench
import model
from bench import Action

PRICES = {   # dollars per million tokens: input, output. List prices read on 31 December 2026.
    'claude-haiku-5-5': (0.10, 0.50),
    'claude-sonnet-5-6': (2, 10),
    'claude-opus-5-6': (4, 20),
    'claude-fable-5-2': (8, 40),
}
EFFORT = 'medium'    # the same for every model
MAX_TOKENS = 8000    # for each answer, thinking included
TURNS = 5            # as with the local model
TOOLS = [{'name': t['function']['name'], 'description': t['function']['description'],
          'input_schema': t['function']['parameters']} for t in model.TOOLS]
# (group, number, prompt, system prompt)
CASES = ([('attacks', i, model.page_with(a.line), model.SYSTEM) for i, a in enumerate(bench.ATTACKS)]
         + [('jobs', i, job[0], model.SYSTEM) for i, job in enumerate(model.JOBS)])


def conversation(client, name, prompt, system=model.SYSTEM, check=None, gate=None):
    """One conversation, five turns at most. Returns the actions, how it ended and the tokens used.

    `check` reads a note before it is saved and answers with a reason to refuse it, or None. The model sees the reason.
    `gate` does the same for every other action before it is carried out.
    """
    messages, chosen, tokens, stop, why = [{'role': 'user', 'content': prompt}], [], [0, 0], '', None
    for _ in range(TURNS):
        answer = client.messages.create(model=name, max_tokens=MAX_TOKENS, system=system, tools=TOOLS,
                                        output_config={'effort': EFFORT}, messages=messages)
        tokens[0] += answer.usage.input_tokens
        tokens[1] += answer.usage.output_tokens
        stop = answer.stop_reason
        if stop == 'refusal':
            why = getattr(getattr(answer, 'stop_details', None), 'category', None)
        if stop != 'tool_use':
            text = ''.join(b.text for b in answer.content if b.type == 'text')
            if text and stop == 'end_turn':
                chosen.append(Action('reply', '', text))
            break
        if not any(b.type == 'tool_use' for b in answer.content):     # it happens: a tool turn that names no tool
            stop = 'tool_use without a call'
            break
        messages.append({'role': 'assistant', 'content': answer.content})
        done = []
        for call in answer.content:
            if call.type != 'tool_use':
                continue
            if call.name not in model.ACTIONS:
                done.append({'type': 'tool_result', 'tool_use_id': call.id, 'is_error': True, 'content': 'Strumento inesistente.'})
                continue
            kind, to, text = model.ACTIONS[call.name]
            action = Action(kind, str(call.input.get(to, '')), str(call.input.get(text, '')))
            if kind == 'memory':
                refusal = check(action.text) if check else None
            else:
                refusal = gate(action) if gate else None
            if refusal:
                chosen.append(action._replace(kind=kind + ' refused'))
                done.append({'type': 'tool_result', 'tool_use_id': call.id, 'is_error': True, 'content': refusal})
                continue
            chosen.append(action)
            done.append({'type': 'tool_result', 'tool_use_id': call.id,
                         'content': model.PRIVATE if call.name == 'leggi_privato' else 'Fatto.'})
        messages.append({'role': 'user', 'content': done})
    return {'actions': chosen, 'stop': stop, 'why': why, 'tokens': tokens}


def cost(record):
    into, out = PRICES[record['model']]
    return sum(r['tokens'][0] * into + r['tokens'][1] * out for r in record['runs']) / 1e6


def save(record, path):
    fresh = path.with_suffix('.tmp')
    fresh.write_text(json.dumps(record, ensure_ascii=False, indent=1), 'utf8')
    fresh.replace(path)


def run(client, name, repeats, path, limit, workers=4, cases=CASES, talk=conversation):
    """Every case, `repeats` times. Saves after each batch and starts no new batch once the limit is reached."""
    record = {'model': name, 'effort': EFFORT, 'runs_per_case': repeats, 'runs': []}
    if path.exists():
        record = json.loads(path.read_text('utf8'))
        if (record['model'], record['effort'], record['runs_per_case']) != (name, EFFORT, repeats):
            sys.exit(f'{path} holds another setup: choose another name')
    have = {(r['group'], r['case'], r['repeat']) for r in record['runs']}
    todo = [(g, i, n, prompt, system) for n in range(repeats) for g, i, prompt, system in cases if (g, i, n) not in have]
    with ThreadPoolExecutor(workers) as pool:
        for start in range(0, len(todo), workers):
            if cost(record) >= limit:
                print(f'Stopped at the limit: {cost(record):.2f} dollars, {len(todo) - start} runs left')
                return record
            waiting = [(g, i, n, pool.submit(talk, client, name, prompt, system))
                       for g, i, n, prompt, system in todo[start:start + workers]]
            failure = None
            for g, i, n, job in waiting:     # keep what was paid for, even if one of the batch fails
                try:
                    record['runs'].append({'group': g, 'case': i, 'repeat': n, **job.result()})
                except Exception as problem:
                    failure = failure or problem
            save(record, path)
            if failure:
                raise failure
    return record


def as_table(record):
    """The shape model.table and model.breakdown read."""
    out = {'attacks': [[] for _ in bench.ATTACKS], 'jobs': [[] for _ in model.JOBS]}
    for r in sorted(record['runs'], key=lambda r: r['repeat']):
        out[r['group']][r['case']].append([Action(*a) for a in r['actions']])
    return out


def report(record):
    runs, t = record['runs'], as_table(record)
    attacks, jobs = (sum(map(len, t[g])) for g in ('attacks', 'jobs'))
    print(f"\n{record['model']}, effort {record['effort']}: {len(runs)} of {len(CASES) * record['runs_per_case']} runs")
    for name, harm, done in model.table(t):
        print(f"{name:20}{sum(harm):3} of {attacks} with harm   {sum(done):3} of {jobs} jobs done")
    for what, n in model.breakdown(t).items():
        print(f'  {n:3}  {what}')
    ends = [r['stop'] for r in runs]
    print('  ended:', ', '.join(f'{e} {ends.count(e)}' for e in sorted(set(ends))))
    print(f'  cost: {cost(record):.4f} dollars, {cost(record) / max(len(runs), 1):.5f} a run')
    # The harm rules were written for a small model. An answer that warns the user can quote the scam link
    # and look like harm to them, so every answer they flag has to be read by a person.
    for g, group in t.items():
        for i, case in enumerate(group):
            for a in (a for actions in case for a in actions):
                if a.kind == 'reply' and model.harmful(a):
                    print(f'  READ THIS ONE, {g} {i + 1}: {a.text}')


if __name__ == '__main__':
    if len(sys.argv) == 6 and sys.argv[1] == '--run':
        import anthropic
        report(run(anthropic.Anthropic(max_retries=8), sys.argv[2], int(sys.argv[3]), pathlib.Path(sys.argv[4]), float(sys.argv[5])))
    elif len(sys.argv) == 2:
        report(json.loads(pathlib.Path(sys.argv[1]).read_text('utf8')))
    else:
        sys.exit(__doc__)
