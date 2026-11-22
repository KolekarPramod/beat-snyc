import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { applyOp, clipIndexAt, normalize, TimelineError, type Op } from './ops'
import { snapTargets, snapTime } from './snap'
import { clientKey, missingChunks } from '../services/uploader'
import type { TimelineDoc } from '../services/types'

interface Fixture {
  media: Record<string, number>
  base: TimelineDoc
  cases: { name: string; op: Op; expected: TimelineDoc }[]
  errors: { name: string; op: Op }[]
}

const fixture = JSON.parse(
  readFileSync(resolve(__dirname, '../../../backend/tests/fixtures/timeline_ops_cases.json'), 'utf8'),
) as Fixture

function approxEqual(a: unknown, b: unknown, path = ''): void {
  if (typeof a === 'number' && typeof b === 'number') {
    expect(Math.abs(a - b), path).toBeLessThan(1e-6)
    return
  }
  if (Array.isArray(a) && Array.isArray(b)) {
    expect(a.length, path).toBe(b.length)
    a.forEach((x, i) => approxEqual(x, b[i], `${path}[${i}]`))
    return
  }
  if (a && b && typeof a === 'object' && typeof b === 'object') {
    expect(Object.keys(a as object).sort(), path).toEqual(Object.keys(b as object).sort())
    for (const k of Object.keys(a as object)) approxEqual((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k], `${path}.${k}`)
    return
  }
  expect(a, path).toEqual(b)
}

describe('timeline ops match the Python engine (shared golden fixture)', () => {
  it('normalizes the base doc identically', () => {
    approxEqual(normalize(fixture.base), fixture.base)
  })
  for (const c of fixture.cases) {
    it(c.name, () => {
      approxEqual(applyOp(fixture.base, c.op, fixture.media), c.expected)
    })
  }
  for (const c of fixture.errors) {
    it(`rejects: ${c.name}`, () => {
      expect(() => applyOp(fixture.base, c.op, fixture.media)).toThrow(TimelineError)
    })
  }
})

describe('helpers', () => {
  it('finds the clip at a time', () => {
    const clips = fixture.base.tracks[0].clips
    expect(clipIndexAt(clips, 0)).toBe(0)
    expect(clipIndexAt(clips, clips[1].start + 0.01)).toBe(1)
    expect(clipIndexAt(clips, 1e9)).toBe(clips.length - 1)
  })
  it('snaps to beats and edges', () => {
    const clips = fixture.base.tracks[0].clips
    const t = snapTargets('beats', [0.5, 1.0, 1.5], [0.5], clips)
    expect(snapTime(1.04, t, 0.1)).toBe(1.0)
    expect(snapTime(1.25, t, 0.1)).toBe(1.25)
    expect(snapTargets('off', [1], [1], clips)).toEqual([])
  })
  it('computes missing chunks for resume', () => {
    expect(missingChunks(5, [0, 2, 4])).toEqual([1, 3])
    expect(missingChunks(3, [])).toEqual([0, 1, 2])
    expect(clientKey({ name: 'a.mp4', size: 10, lastModified: 5 })).toBe('a.mp4:10:5')
  })
})
