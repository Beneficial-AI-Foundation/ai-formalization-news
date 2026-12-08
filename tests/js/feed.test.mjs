// Tests for the news list logic (site/feed-core.js): grouping, the Top order and the URL.
// Run with: node --test 'tests/js/*.test.mjs'
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const Feed = require('../../site/feed-core.js');

function item(id, published, extra = {}) {
  return { id, published, title: id, ...extra };
}

const ids = (entries) => entries.map((e) => e.lead.id);

test('entriesOf groups items and picks the lead', () => {
  const items = [
    item('u:new', '2026-12-08T10:00:00Z', { group: 'u:lead' }),
    item('u:solo', '2026-12-08T09:00:00Z'),
    item('u:lead', '2026-12-07T10:00:00Z', { group: 'u:lead' }),
  ];
  const entries = Feed.entriesOf(items);
  assert.deepEqual(ids(entries), ['u:lead', 'u:solo']);
  assert.deepEqual(entries[0].related.map((m) => m.id), ['u:new']);
  // With the lead filtered out, the oldest remaining member leads.
  const filtered = Feed.entriesOf(items.filter((i) => i.id !== 'u:lead'));
  assert.equal(filtered[0].lead.id, 'u:new');
});

test('Newest keeps the order; Top orders by rank', () => {
  const entries = Feed.entriesOf([
    item('u:a', '2026-12-08T10:00:00Z', { rank: 20430.1 }),
    item('u:b', '2026-12-07T10:00:00Z', { rank: 20440.5 }),
    item('u:c', '2026-12-06T10:00:00Z', { rank: 20435.0 }),
  ]);
  assert.equal(Feed.sortEntries(entries, 'newest'), entries);
  assert.deepEqual(ids(Feed.sortEntries(entries, 'top')), ['u:b', 'u:c', 'u:a']);
  assert.deepEqual(ids(entries), ['u:a', 'u:b', 'u:c']); // not sorted in place
});

test('a group is ranked by any member, even when its lead is filtered out', () => {
  const entries = Feed.entriesOf([
    item('u:solo', '2026-12-08T10:00:00Z', { rank: 20431 }),
    item('u:repost', '2026-12-07T10:00:00Z', { group: 'u:lead', rank: 20440 }),
  ]);
  assert.deepEqual(ids(Feed.sortEntries(entries, 'top')), ['u:repost', 'u:solo']);
});

test('ties go to the newest item shown, then the lower id; unranked rows come last', () => {
  const entries = Feed.entriesOf([
    item('u:old-legacy', '2026-12-01T10:00:00Z'),
    item('u:z', '2026-12-08T10:00:00Z', { rank: 20440 }),
    item('u:y', '2026-12-08T10:00:00Z', { rank: 20440 }),
    item('u:legacy', '2026-12-08T11:00:00Z', { rank: null }),
    item('u:x', '2026-12-05T10:00:00Z', { rank: 20440 }),
    item('u:grp', '2026-12-02T10:00:00Z', { group: 'u:grp', rank: 20440 }),
    item('u:grp2', '2026-12-08T12:00:00Z', { group: 'u:grp', rank: 20440 }),
  ].sort((a, b) => (a.published < b.published ? 1 : -1)));
  assert.deepEqual(ids(Feed.sortEntries(entries, 'top')), ['u:grp', 'u:y', 'u:z', 'u:x', 'u:legacy', 'u:old-legacy']);
});

test('Top orders every entry before the page is cut', () => {
  const items = [];
  for (let n = 0; n < 60; n++) {
    const day = String(28 - Math.floor(n / 3)).padStart(2, '0');
    items.push(item(`u:${n}`, `2026-11-${day}T${String(n % 3 + 10)}:00:00Z`, { rank: 20400 + (59 - n) / 100 }));
  }
  items.push(item('u:oldest-best', '2026-11-01T00:00:00Z', { rank: 20500 })); // row 61 in Newest
  const top = Feed.pageOf(items, 'top', false, 50);
  assert.equal(top.shown.length, 50);
  assert.equal(top.shown[0].lead.id, 'u:oldest-best');
  assert.equal(top.entries.length, 61);
  const newest = Feed.pageOf(items, 'newest', false, 50);
  assert.ok(!newest.shown.some((e) => e.lead.id === 'u:oldest-best'));
  assert.equal(Feed.pageOf(items, 'newest', true, 50).shown.length, 61);
});

test('sort=top in the query chooses Top; anything else is Newest', () => {
  assert.equal(Feed.sortFromSearch('?sort=top'), 'top');
  assert.equal(Feed.sortFromSearch('?q=lean&type=papers&sort=top'), 'top');
  assert.equal(Feed.sortFromSearch(''), 'newest');
  assert.equal(Feed.sortFromSearch('?sort=newest'), 'newest');
  assert.equal(Feed.sortFromSearch('?sort=TOP'), 'newest');
});

test('the URL keeps Top through filters, sources and searches', () => {
  const p = '/ai-formalization-news/';
  const back = (url) => Feed.sortFromSearch(new URL(url, 'https://example.org').search);
  // Type filter in the hash, Top in the query.
  assert.equal(Feed.buildUrl(p, { filter: 'papers', sort: 'top' }), p + '?sort=top#papers');
  assert.equal(back(p + '?sort=top#papers'), 'top');
  // Choosing a source moves the state into the query string, Top included.
  const withSource = Feed.buildUrl(p, { filter: 'papers', source: 'afp', sort: 'top' });
  assert.equal(withSource, p + '?type=papers&source=afp&sort=top');
  assert.equal(back(withSource), 'top');
  // Entering a search keeps Top; leaving it puts the filter back in the hash.
  const searching = Feed.buildUrl(p, { q: 'isabelle', filter: 'papers', sort: 'top' });
  assert.equal(searching, p + '?q=isabelle&type=papers&sort=top');
  assert.equal(Feed.buildUrl(p, { q: null, filter: 'papers', sort: 'top' }), p + '?sort=top#papers');
  // Newest is the default and leaves no trace; other anchors survive without a filter.
  assert.equal(Feed.buildUrl(p, { filter: 'all', sort: 'newest' }), p);
  assert.equal(Feed.buildUrl(p, { filter: 'papers', sort: 'newest' }), p + '#papers');
  assert.equal(Feed.buildUrl(p, { filter: 'all', sort: 'top', otherHash: '#sources' }), p + '?sort=top#sources');
  assert.equal(Feed.buildUrl(p, { filter: 'all', sort: 'newest', otherHash: '#sources' }), p + '#sources');
  // Clearing everything returns to the plain page.
  assert.equal(Feed.buildUrl(p, { filter: 'all', source: null, q: '', sort: 'newest' }), p);
});
