import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Xsxk } from '../upstream/lib/zdbk/xsxk.ts'
import { taskSections, sectionView } from '../upstream/lib/zdbk/selection-task.ts'
import { Operations } from '../operations.mjs'
import { adapter } from '../server.mjs'

// Route a fixture through the ordinary query, including row filtering, projection and MCP serialization.
async function query(rs, yxrs, ylxs = '0') {
  const course = 'MATH1136G'
  const id = '(2026-2027-2)-' + course
  const xk = new Xsxk({
    url: path => path,
    async postJson(path) {
      if (path.endsWith('cxZzxkGhbDdkcList.html')) return [{ kcdm:course, kcmc:'Calculus', xkkh:'T'+id }]
      assert.ok(path.endsWith('cxZzxkGhbJxbList.html'))
      return [{ xkkh:id+'-1', rs, yxrs, userModel:{}, unused:'not public' }]
    },
  }, { xn:'2026-2027', xq:'2', xnxq:'(2026-2027-2)-', ylxs, categories:[{ dl:'xk_9', kind:'search' }] })
  const call = adapter(new Operations(async (op, flags) => {
    assert.equal(op, 'zdbk.selection.sections')
    return { sections:(await taskSections(xk, flags)).map(sectionView) }
  }))
  const result = await call('zju_query', { op:'zdbk.selection.sections', args:{ course } })
  const parsed = JSON.parse(result.content[0].text)
  assert.equal(parsed.ok, true, parsed.message)
  const { course:name, code, section, ...counts } = parsed.data.sections[0]
  assert.equal(code, course)
  return counts
}

test('distinguishes pending counts from available seats', async () => {
  assert.deepEqual(await query('66/238', '4~70'), {remaining:66, capacity:238, pendingMajor:4, pendingTotal:70})
})
test('keeps negative remaining seats, a full class and real zero counts', async () => {
  assert.deepEqual(await query(' -10 / 85 ', '0 ~ 0'), {remaining:-10, capacity:85, pendingMajor:0, pendingTotal:0})
  assert.deepEqual(await query('0/80', '0~3'), {remaining:0, capacity:80, pendingMajor:0, pendingTotal:3})
})
test('hidden, absent or malformed counts are omitted, not zero', async () => {
  for (const value of [undefined, null, '', '--', '3~', '7', '1~5~8', '-1~2']) {
    assert.deepEqual(await query('1/2', value), {remaining:1, capacity:2})
  }
  assert.deepEqual(await query('1/2', '1~5', '2'), {remaining:1, capacity:2})
  assert.deepEqual(await query('--', '1~5'), {pendingMajor:1, pendingTotal:5})
})
