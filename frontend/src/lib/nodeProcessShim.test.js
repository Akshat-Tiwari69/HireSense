import { describe, expect, it } from 'vitest';

import { installNextTick } from './nodeProcessShim';

describe('the process.nextTick shim for simple-peer', () => {
  it('runs callbacks later, with their arguments', async () => {
    const scope = {};
    installNextTick(scope);

    const calls = [];
    scope.process.nextTick((...args) => calls.push(args), 'a', 2);
    expect(calls).toEqual([]);
    await Promise.resolve();
    expect(calls).toEqual([['a', 2]]);
    expect(scope.process).toMatchObject({ env: {}, browser: true });
  });

  it('keeps an existing process and nextTick', () => {
    const nextTick = () => {};
    const scope = { process: { env: { A: '1' }, nextTick } };
    installNextTick(scope);
    expect(scope.process.nextTick).toBe(nextTick);

    const withoutTick = { process: { env: {} } };
    installNextTick(withoutTick);
    expect(typeof withoutTick.process.nextTick).toBe('function');
    expect(withoutTick.process.env).toEqual({});
  });
});
