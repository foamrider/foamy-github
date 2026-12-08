const assert = require('node:assert/strict')
const test = require('node:test')
const Model = require('../Model.js')

test('folder rows preserve legacy depth and merge duplicates using the deepest scan', () => {
  assert.deepEqual(Model.parseFolderRows([' ~/Projects ', {path:'~/Projects',depth:3}, {path:'/tmp/repo',depth:0}]), {
    folders: [{path:'~/Projects',depth:3}, {path:'/tmp/repo',depth:0}], error: ''
  })
  assert.deepEqual(Model.parseFolderRows([]).folders, [])
  // A QML `var` signal argument is an array-like sequence on Qt 6.12.
  assert.deepEqual(Model.parseFolderRows({length: 1, 0: {path:'/home/u/Tøst', depth:2}}), {
    folders: [{path:'/home/u/Tøst', depth:2}], error: ''
  })
  assert.deepEqual(Model.repositoryFolders({repositoryFolders:[]}), [])
  assert.deepEqual(Model.repositoryFolders({}), [])
})

test('folder rows reject empty paths, relative paths, invalid depths and oversized lists', () => {
  for (const path of ['', 'Projects', '~someone/Projects'])
    assert.match(Model.parseFolderRows([{path,depth:2}]).error, /absolute path/)
  for (const depth of [-1,6,1.5,'2',null,true])
    assert.match(Model.parseFolderRows([{path:'/tmp',depth}]).error, /scan depth/)
  assert.match(Model.parseFolderRows(Array(33).fill('/tmp')).error, /32/)
})

test('unavailable repositories stay visible and cannot reuse old safety checks', () => {
  const before = {...Model.defaultStatus(), repos:[{path:'/repo', label:'repo', complete:true,
    ahead:1, behind:2, dirtyCount:3, affected:true}]}
  const after = Model.unavailableStatus(before, 'Scan limit reached')
  assert.equal(after.ok, false)
  assert.equal(after.totals.unavailableRepos, 1)
  assert.equal(after.repos[0].affected, true)
  assert.equal(after.repos[0].complete, false)
  assert.equal(after.repos[0].behind, 0)
  assert.match(Model.repositoryMeta(after.repos[0]), /Status unavailable.*Scan limit/)
})

test('status parser rejects oversized messages, repository lists and invalid rows', () => {
  const row = {path:'/repo', name:'repo', owner:'projects', label:'repo', branch:'main', upstream:'',
    ahead:0, behind:0, dirtyCount:0, complete:false, affected:true, error:'Timeout'}
  const status = repos => JSON.stringify({ok:true, repos})
  const cases = [
    ['a valid row', status([row]), true],
    ['a malformed watcher acknowledgement', JSON.stringify({ok:true, repos:[], watchRequestComplete:'yes'}), false],
    ['a reported timed repository', JSON.stringify({ok:true, repos:[row], timedRepositories:['/repo']}), true],
    ...[['/other'], ['/repo', '/repo'], null, 'repo', [5], Array(257).fill('/repo')].map(value =>
      ['invalid timed repository list', JSON.stringify({ok:true, repos:[row], timedRepositories:value}), false]),
    ['over 8 MiB', 'x'.repeat(8 * 1024 * 1024 + 1), false],
    ['257 repositories', status(Array(257).fill(row)), false],
    ['a row without its fields', status([{complete:true}]), false],
    ['a negative count', status([{...row, dirtyCount:-1}]), false],
    ['a text field over 4096 characters', status([{...row, label:'x'.repeat(4097)}]), false],
    ['a text field that is not a string', status([{...row, branch:5}]), false],
    ['an unsafe count', status([{...row, ahead:2 ** 53}]), false],
    ['a fractional count', status([{...row, behind:1.5}]), false],
    ['a number', '5', false],
    ['null', 'null', false],
    ['an array', '[]', false],
    ['repos is a string', JSON.stringify({ok:true, repoCount:1, repos:'broken'}), false],
    ['an object without ok', '{}', false],
    ['ok that is not true', JSON.stringify({ok:1, repos:[row]}), false],
    ['ok false', JSON.stringify({ok:false, repos:[row]}), false],
  ]
  for (const [label, raw, accepted] of cases) {
    const result = Model.parseStatus(raw)
    if (accepted) assert.equal(result.ok, true, label)
    else {
      // A rejected status says why.
      assert.equal(result.ok, false, label)
      assert.ok(typeof result.error === 'string' && result.error !== '', label)
    }
  }
})

test('ordinary, legacy and unavailable status have no watch usage', () => {
  assert.equal(Model.defaultStatus().watchUsage, null)
  for (const fields of [{}, {timedRepositories:[], watchRequestComplete:true}, {watchUsage:null}]) {
    const parsed = Model.parseStatus(JSON.stringify({ok:true, ...fields}))
    assert.equal(parsed.ok, true)
    assert.equal(parsed.watchUsage, null)
  }
  const previous = Model.parseStatus('{"ok":true,"watchUsage":{"used":12,"limit":8192}}')
  assert.equal(Model.unavailableStatus(previous, 'Watcher stopped').watchUsage, null)
})

test('watch usage stays within the installed count and watch limit bounds', () => {
  const parse = watchUsage => Model.parseStatus(JSON.stringify({ok:true, watchUsage}))
  for (const usage of [{used:0, limit:8192}, {used:23, limit:9500}, {used:16384, limit:16384}]) {
    const parsed = parse(usage)
    assert.equal(parsed.ok, true)
    assert.deepEqual(parsed.watchUsage, usage)
  }
  for (const usage of [[], '8192', {}, {limit:8192}, {used:0}, {used:-1, limit:8192},
    {used:8193, limit:8192}, {used:3.5, limit:8192}, {used:'3', limit:8192},
    {used:1, limit:8191}, {used:1, limit:16385}, {used:1, limit:8192.5}, {used:1, limit:'8192'}]) {
    assert.equal(parse(usage).ok, false, JSON.stringify(usage))
  }
})

test('watcher retries back off from 30 seconds to 30 minutes and reset after a stable run', () => {
  let current = Model.WATCH_RETRY_MIN_MS
  const delays = []
  for (let i = 0; i < 9; i++) { const r = Model.watchRetry(current, 1000); delays.push(r.delay); current = r.next }
  assert.deepEqual(delays.map(d => d / 1000), [30, 60, 120, 240, 480, 960, 1800, 1800, 1800])
  assert.equal(Model.watchRetry(current, 11 * 60 * 1000).delay, 30000)
})

test('status rows accept an optional syncError string and reject other types', () => {
  const row = {path:'/repo', name:'repo', owner:'projects', label:'repo', branch:'main', upstream:'',
    ahead:0, behind:0, dirtyCount:0, complete:true, affected:false, error:''}
  assert.equal(Model.parseStatus(JSON.stringify({ok:true, repos:[row]})).repos[0].syncError, '')
  assert.equal(Model.parseStatus(JSON.stringify({ok:true, repos:[{...row, syncError:'x'}]})).ok, true)
  assert.equal(Model.parseStatus(JSON.stringify({ok:true, repos:[{...row, syncError:5}]})).ok, false)
})

test('clean repositories whose last fetch failed stay listed with their error', () => {
  const clean = {path:'/a', affected:false, syncError:''}
  const failed = {path:'/b', affected:false, syncError:'Permission denied (publickey).'}
  const dirty = {path:'/c', affected:true, syncError:''}
  assert.deepEqual(Model.displayedRepos([clean, failed, dirty]).map(r => r.path), ['/b', '/c'])
  assert.deepEqual(Model.displayedRepos(undefined), [])
})

test('per-repository trust: entries carry path and identity', () => {
  const a = {path: '/a', identity: '1:2:3'}, b = {path: '/b', identity: '4:5:6'}
  assert.equal(Model.migrationEntries({trustedRepositories: [{path: 'rel', identity: '1'}]}, '/home/me'), null)
  assert.deepEqual(Model.migrationEntries({trustedRepositories: [{...a, path: '~/repo'}, b]}, '/home/me'), [{...a, path: '/home/me/repo'}, b])
  assert.deepEqual(Model.migrationEntries({trustedRepositories: ['/old/path', '~/old', b]}, '/home/me'), [b])
  assert.equal(Model.migrationEntries({trustedRepositories: ['relative', b]}, '/home/me'), null)
  assert.deepEqual(Model.migrationEntries({}), [])
  assert.deepEqual(Model.withTrust([a], b, true), [a, b])
  assert.deepEqual(Model.withTrust([a, b], a, false), [b])
  assert.deepEqual(Model.withTrust([a], {path: '/a', identity: '9:9:9'}, true), [{path: '/a', identity: '9:9:9'}])
  assert.ok(Model.isTrusted([a], {path: '/a', identity: '1:2:3'}))
  assert.ok(!Model.isTrusted([a], {path: '/a', identity: '1:2:4'}), 'a replaced repository is not trusted')
  assert.equal(Model.validTrustedList([a]), true)
  assert.match(Model.validTrustedList(['/a']), /absolute/)
  assert.match(Model.validTrustedList(Array(257).fill(a)), /256/)
  const rows = [{label:'b', usesLfs:true}, {label:'A', usesLfs:true}, {label:'c', usesLfs:false}]
  assert.deepEqual(Model.trustListRepos(rows, []).map(r => r.label), ['A', 'b'])
})

test('Pull all takes the repositories a row would pull', () => {
  const behind = {path:'/a', complete:true, behind:2, ahead:0, dirtyCount:0}
  const dirty = {...behind, path:'/b', dirtyCount:1}
  const diverged = {...behind, path:'/c', ahead:1}
  const current = {...behind, path:'/d', behind:0}
  const unchecked = {...behind, path:'/e', complete:false}
  assert.deepEqual(Model.pullableRepos([behind, dirty, diverged, current, unchecked, null]).map(r => r.path), ['/a'])
  assert.equal(Model.canPull(behind), true)
  assert.equal(Model.canPull(dirty), false, 'local changes stay with lazygit')
  assert.deepEqual(Model.pullableRepos(undefined), [])
})

test('Settings lists repositories using LFS, every other trusted one found, and every approval not found', () => {
  const dotfiles = {label:'.dotfiles', path:'/home/me/.dotfiles', identity:'1:1:1', usesLfs:false}
  const assets = {label:'assets', path:'/home/me/assets', identity:'2:2:2', usesLfs:true}
  const site = {label:'site', path:'/home/me/site', identity:'3:3:3', usesLfs:false}
  const trusted = [{path: site.path, identity: site.identity}, {path: '/gone', identity: '9:9:9'}]
  assert.deepEqual(Model.trustListRepos([dotfiles, assets, site], []).map(r => r.label), ['assets'])
  assert.deepEqual(Model.trustListRepos([dotfiles, site], []), [], 'nothing to list: the section hides')
  // A trusted repository that doesn't use LFS is listed, so its trust can be
  // removed, and so is an approval whose checkout is missing or offline.
  const listed = Model.trustListRepos([dotfiles, assets, site], trusted)
  assert.deepEqual(listed.map(r => [r.label, r.path, r.missing === true]),
    [['assets', '/home/me/assets', false], ['gone', '/gone', true], ['site', '/home/me/site', false]])
  assert.equal(Model.isTrusted(trusted, listed[1]), true, 'its switch shows it on, and turning it off removes it')
  // A repository whose identity changed isn't covered: its old approval is
  // listed as not found, the repository itself isn't.
  assert.deepEqual(Model.trustListRepos([{...site, identity: '3:3:4'}], trusted).map(r => [r.label, r.identity, r.missing === true]),
    [['gone', '9:9:9', true], ['site', '3:3:3', true]])
  // Toggling one repository never drops another's record, listed, found or not.
  assert.deepEqual(Model.withTrust(trusted, assets, true).map(e => e.path), ['/home/me/site', '/gone', '/home/me/assets'])
  assert.deepEqual(Model.withTrust(trusted, assets, false), trusted)
  assert.deepEqual(Model.withTrust(trusted, listed[1], false), [trusted[0]])
  assert.deepEqual(Model.migrationEntries({trustedRepositories: trusted}), trusted)
})

test('Pull all asks about the pullable repositories not trusted at their current identity', () => {
  const a = {label:'a', path:'/r/a', identity:'1:1:1', behind:1}
  const b = {label:'b', path:'/r/b', identity:'2:2:2', behind:1}
  const moved = {label:'c', path:'/r/c', identity:'3:3:4', behind:1}
  const noIdentity = {label:'d', path:'/r/d', identity:'', behind:1}
  const trusted = [{path:'/r/a', identity:'1:1:1'}, {path:'/r/c', identity:'3:3:3'}]
  const asked = Model.untrustedPullable([a, b, moved, noIdentity], trusted)
  // Only what can be trusted, as it was inspected; nothing more than shown.
  assert.deepEqual(asked, [{label:'b', path:'/r/b', identity:'2:2:2'}, {label:'c', path:'/r/c', identity:'3:3:4'}])
  assert.deepEqual(Model.untrustedPullable([a], trusted), [])
  // One without an identity can't be approved: the prompt names it apart.
  assert.deepEqual(Model.unapprovablePullable([a, b, moved, noIdentity]), [{label:'d', path:'/r/d', identity:''}])
  assert.deepEqual(Model.unapprovablePullable([a, b]), [])
  // A list with another identity or another repository is another prompt.
  assert.equal(Model.promptKey(asked), Model.promptKey(JSON.parse(JSON.stringify(asked))))
  assert.notEqual(Model.promptKey(asked), Model.promptKey([asked[0], {...asked[1], identity:'3:3:5'}]))
  assert.notEqual(Model.promptKey(asked), Model.promptKey([asked[0]]))
  // What the prompt binds Pull all to: every repository it would pull.
  const targets = Model.pullTargets([a, b, moved, noIdentity])
  assert.deepEqual(targets.map(t => [t.path, t.identity]), [['/r/a', '1:1:1'], ['/r/b', '2:2:2'], ['/r/c', '3:3:4'], ['/r/d', '']])
  assert.notEqual(Model.promptKey(targets), Model.promptKey(Model.pullTargets([a, b, {...moved, identity:'3:3:5'}, noIdentity])))
})

test('the warning line after Pull all counts the repositories that cannot be trusted', () => {
  const failure = {label:'%1 has no upstream branch', values:['d']}
  assert.deepEqual(Model.pullAllErrors(['b'], [failure], 2), [
    {label:'Not pulled: %1. Pull all pulls only trusted repositories; pull each from its row.', values:['b'], count:1},
    {label:"%1 repositories can't be trusted, so Pull all didn't pull them; pull each from its row.", values:[2], count:2},
    failure])
  assert.deepEqual(Model.pullAllErrors([], [], 0), [])
})

test('a Pull all step carries only its own approval at the identity it was queued with', () => {
  const trusted = [{path:'/r/a', identity:'1:1:1'}, {path:'/r/b', identity:'2:2:2'}]
  assert.deepEqual(Model.stepApprovals(trusted, {path:'/r/a', identity:'1:1:1'}), [{path:'/r/a', identity:'1:1:1'}])
  // A replacement approved at that path meanwhile isn't this step's.
  assert.deepEqual(Model.stepApprovals([{path:'/r/a', identity:'9:9:9'}], {path:'/r/a', identity:'1:1:1'}), [])
  assert.deepEqual(Model.stepApprovals(trusted, {path:'/r/c', identity:''}), [])
})

test('status rows carry optional usesLfs/trusted booleans', () => {
  const row = {path:'/repo', name:'repo', owner:'p', label:'repo', branch:'main', upstream:'',
    ahead:0, behind:0, dirtyCount:0, complete:true, affected:false, error:''}
  const parsed = Model.parseStatus(JSON.stringify({ok:true, repos:[row]}))
  assert.equal(parsed.repos[0].usesLfs, false)
  assert.equal(parsed.repos[0].trusted, false)
  assert.equal(Model.parseStatus(JSON.stringify({ok:true, repos:[{...row, usesLfs:'yes'}]})).ok, false)
})

test('fetch helper output is validated before reporting', () => {
  assert.equal(Model.fetchOutcome(1, '', 'error: cannot create cache lock').status, 'error')
  assert.equal(Model.fetchOutcome(1, '', 'error: cannot create cache lock').message, 'error: cannot create cache lock')
  assert.equal(Model.fetchOutcome(1, '{}', '').status, 'error')
  assert.equal(Model.fetchOutcome(1, 'garbage', '').message, 'Repository synchronization failed')
  assert.deepEqual(Model.fetchOutcome(1, JSON.stringify({ok: false, failures: [{}, {}]}), ''), {status: 'done', message: '', failed: 2})
  assert.equal(Model.fetchOutcome(0, JSON.stringify({ok: true, failures: []}), '').failed, 0)
  assert.equal(Model.fetchOutcome(0, JSON.stringify({busy: true, message: 'x'}), '').status, 'busy')
  // Output that is not a fetch report is never "Fetch complete".
  assert.equal(Model.fetchOutcome(0, '[]', '').status, 'error')
  assert.equal(Model.fetchOutcome(0, '{"ok":true}', '').status, 'error')
  // The warning line gets at most 240 characters of stderr.
  assert.equal(Model.fetchOutcome(1, '', 'e'.repeat(300)).message.length, 240)
})

test('a push or pull reply gives its key and values, else its message', () => {
  const pushed = {ok: true, operation: 'push', message: 'Pushed 2 commits for site', key: 'Pushed %1 commits for %2', values: [2, 'site'], count: 2}
  assert.deepEqual(Model.actionMessage(pushed, 'x'), {label: 'Pushed %1 commits for %2', values: [2, 'site'], count: 2})
  const refused = {ok: false, message: 'site has no upstream branch', key: '%1 has no upstream branch', values: ['site']}
  assert.deepEqual(Model.actionMessage(refused, 'x'), {label: '%1 has no upstream branch', values: ['site']})
  assert.deepEqual(Model.actionMessage({...refused, values: Array(8).fill('x'.repeat(4096))}, 'x').label, '%1 has no upstream branch')
  // No key (an older helper, Git's own error) or no message: no values.
  assert.deepEqual(Model.actionMessage({ok: false, message: 'fatal: origin is gone'}, 'x'), {label: 'fatal: origin is gone'})
  assert.deepEqual(Model.actionMessage({ok: false}, 'Repository action failed'), {label: 'Repository action failed'})
  // A key, values or count of the wrong shape or size: the English message.
  const cases = [
    ['a key that is not a string', {key: 5}],
    ['an empty key', {key: ''}],
    ['a key over 4096 characters', {key: 'x'.repeat(4097)}],
    ['values that are not a list', {values: 'site'}],
    ['an object among the values', {values: [{}, 'site']}],
    ['a fraction among the values', {values: [1.5, 'site']}],
    ['nine values', {values: Array(9).fill('site')}],
    ['a value over 4096 characters', {values: [2, 'x'.repeat(4097)]}],
    ['a count that is not a number', {count: '2'}],
    ['a negative count', {count: -1}],
  ]
  for (const [what, change] of cases)
    assert.deepEqual(Model.actionMessage({...pushed, ...change}, 'x'), {label: 'Pushed 2 commits for site'}, what)
})

test('the pick-folder reply gives a path, a cancel or an error code', () => {
  assert.deepEqual(Model.folderPickReply(0, '{"ok":true,"path":"/home/me/Code"}\n'), {path: '/home/me/Code'})
  assert.deepEqual(Model.folderPickReply(0, 'noise\n{"ok":true,"cancelled":true}\n'), {cancelled: true})
  assert.deepEqual(Model.folderPickReply(1, '{"ok":false,"code":"NO_SESSION_BUS","error":"no bus"}\n'), {error: 'NO_SESSION_BUS'})
  assert.deepEqual(Model.folderPickReply(1, '{"ok":false,"code":"PORTAL_UNAVAILABLE","error":"x"}'), {error: 'PORTAL_UNAVAILABLE'})
  // The timeout backstop, garbage, a relative path, a code that isn't one.
  assert.deepEqual(Model.folderPickReply(124, ''), {error: 'PORTAL_FAILED'})
  assert.deepEqual(Model.folderPickReply(137, ''), {error: 'PORTAL_FAILED'})
  assert.deepEqual(Model.folderPickReply(0, 'not json'), {error: 'FAILED'})
  assert.deepEqual(Model.folderPickReply(0, '{"ok":true,"path":"Code"}'), {error: 'FAILED'})
  assert.deepEqual(Model.folderPickReply(1, '{"ok":false,"code":"<b>x</b>"}'), {error: 'FAILED'})
  assert.deepEqual(Model.folderPickReply(1, '{"ok":true,"path":"/a"}'), {error: 'FAILED'})
})

test('a trust change is a revocation only when an entry the job had is gone', () => {
  const a = { path: '/r/a', identity: '1:1:1|2:2:2' }
  const b = { path: '/r/b', identity: '3:3:3|4:4:4' }
  const list = (...entries) => JSON.stringify(entries)
  const cases = [
    ['', list(), false],                                       // no job started yet
    [list(), list(a), false],                                  // a grant
    [list(a), list(a, b), false],
    [list(a), '*', false],                                     // the old global switch trusts everything
    [list(a), list(a), false],
    [list(a, b), list(b), true],                               // an entry removed
    [list(a), list({ path: a.path, identity: '9:9:9|9:9:9' }), true], // same path, other repository
    ['*', list(a), true],                                      // the global switch turned off
    [list(a), 'not json', true],
  ]
  for (const [before, now, revoked] of cases)
    assert.equal(Model.trustRevoked(before, now), revoked, `${before} -> ${now}`)
})
