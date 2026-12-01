import { expect, test } from '@playwright/test'
import { loginPage } from './helpers/auth'

// WEB-R1C R1C-2 real-browser counterexample: fast vehicle switch A→B→A while the FIRST A readiness
// answer is held back at the network layer and finally released saying "everything allowed". The
// console must keep using only the newest A answer.
// WEB-R4-HF1: no longer opt-in. Every NEWER A answer is the real server answer forced to "frozen /
// nothing allowed" at the network layer, so the run does not depend on DOWNLINK_FROZEN of the
// environment (CI compose runs unfrozen): any enabled control after the stale release can only come
// from the stale answer. Also: when readiness requests fail, every control is disabled.

test('A→B→A with a late permissive answer never enables controls; failure disables all', async ({
  page,
  request,
}) => {
  test.setTimeout(90_000)
  await loginPage(page, request)
  const sel = page.getByTestId('console-vehicle')
  await expect(sel).toBeVisible()
  // select 可见 ≠ 选项已加载（异步快照渲染）：等待真实车辆选项（R001/R002）真正挂载后再读，
  // 不放大全局超时、不改变任何后续安全断言
  await expect
    .poll(() => sel.locator('option').evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value)), {
      timeout: 15_000,
      message: '真实车辆选项未加载',
    })
    .toEqual(expect.arrayContaining(['R001', 'R002']))
  const options = await sel
    .locator('option')
    .evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value))
  expect(options.length).toBeGreaterThanOrEqual(2)
  const [A, B] = options.includes('R001') && options.includes('R002') ? ['R001', 'R002'] : options
  await sel.selectOption(B)
  await page.waitForTimeout(800)

  let firstA: null | ((body: string) => Promise<void>) = null
  let aCount = 0
  await page.route(/\/api\/v1\/robots\/[^/]+\/operation-readiness$/, async (route) => {
    const url = route.request().url()
    const real = await route.fetch()
    const body = await real.json()
    if (url.includes(`/robots/${A}/`)) {
      aCount += 1
      if (aCount === 1) {
        // hold the first A answer, and forge it to "everything allowed" when released late
        const forged = {
          ...body,
          control_frozen: false,
          freeze_scope: null,
          freeze_reasons: [],
          actions: Object.fromEntries(
            Object.entries(body.actions).map(([k, v]) => [
              k,
              { ...(v as object), allowed: true, reasons: [] },
            ]),
          ),
        }
        await new Promise<void>((resolve) => {
          firstA = async () => {
            await route.fulfill({ response: real, json: forged })
            resolve()
          }
        })
        return
      }
    }
    // every other answer: the real server body, forced to the frozen deny-all decision
    const denied = {
      ...body,
      control_frozen: true,
      freeze_scope: 'ALL',
      freeze_reasons: ['DOWNLINK_FROZEN'],
      actions: Object.fromEntries(
        Object.entries(body.actions).map(([k, v]) => [
          k,
          { ...(v as object), allowed: false, reasons: ['CONTROL_FROZEN'] },
        ]),
      ),
    }
    await route.fulfill({ response: real, json: denied })
  })

  await sel.selectOption(A) // first A request (held)
  await sel.selectOption(B)
  await sel.selectOption(A) // second A request (forced frozen answer)
  await expect(page.locator('[data-dim="ready"]')).toContainText(/已冻结|未就绪/, { timeout: 10_000 })
  expect(firstA).not.toBeNull()
  // release the stale permissive answer and sample the bar continuously for 900 ms (shorter than
  // the 1 s poll interval, so a newer poll cannot mask an applied stale answer)
  const bar = page.getByTestId('console-action-bar')
  // the newest A answer (frozen) is applied at this point; only now release the stale one
  const release = firstA!('')
  const enabledSeen: string[] = []
  const until = Date.now() + 900
  while (Date.now() < until) {
    const enabled = await bar.evaluate((el) =>
      [...el.querySelectorAll('button')]
        .filter((b) => !(b as HTMLButtonElement).disabled)
        .map((b) => b.textContent?.trim() || ''),
    )
    enabledSeen.push(...enabled)
    await page.waitForTimeout(40)
  }
  await release
  console.log(`R1C_RACE enabled_after_stale_release=${JSON.stringify([...new Set(enabledSeen)])}`)
  expect(enabledSeen, 'a stale A answer enabled controls after A→B→A').toEqual([])
  for (const b of await bar.getByRole('button').all()) await expect(b, await b.innerText()).toBeDisabled()
  await expect(page.locator('[data-dim="ready"]')).toContainText(/已冻结|未就绪/)

  // readiness endpoint failing → nothing usable, explicit reason
  await page.unroute(/\/api\/v1\/robots\/[^/]+\/operation-readiness$/)
  await page.route(/\/api\/v1\/robots\/[^/]+\/operation-readiness$/, (route) =>
    route.fulfill({ status: 503, body: '{}' }),
  )
  await expect(bar).toContainText('控制资格查询失败', { timeout: 5000 })
  for (const b of await bar.getByRole('button').all()) await expect(b, await b.innerText()).toBeDisabled()
  for (const b of await page
    .getByTestId('console-control-panel')
    .locator('.device-actions button, [data-action]')
    .all())
    await expect(b).toBeDisabled()
})
