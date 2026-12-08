/*
 * Feed core for the BAIF news page: how the news list is grouped into entries,
 * how the Top view orders them, and how the page's state is written to its URL.
 *
 * Shared by the page (app.js) and by the Node tests (loaded with require), so
 * both run exactly the same logic.
 */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module && module.exports) {
    module.exports = api;
  } else {
    root.BAIFFeed = api;
  }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  // Items with the same "group" show as one entry, placed where its newest item would be.
  // The item the group is named after leads; when the type or source filter leaves it out,
  // the oldest remaining item leads. The others are its related items, newest first.
  // "items" must be newest first.
  function entriesOf(items) {
    var out = [];
    var byGroup = {};
    items.forEach(function (item) {
      var g = item.group;
      if (!g) {
        out.push({ lead: item, related: [] });
        return;
      }
      if (!byGroup[g]) {
        byGroup[g] = { group: g, members: [] };
        out.push(byGroup[g]);
      }
      byGroup[g].members.push(item);
    });
    return out.map(function (e) {
      if (!e.members) return e;
      var lead = e.members.filter(function (m) { return m.id === e.group; })[0] || e.members[e.members.length - 1];
      return { lead: lead, related: e.members.filter(function (m) { return m !== lead; }) };
    });
  }

  function members(entry) {
    return [entry.lead].concat(entry.related || []);
  }

  // Every item of a group carries the group's rank (news/rank.py); null when the data
  // has none, as in a news.json written before ranks existed.
  function entryRank(entry) {
    var ms = members(entry);
    for (var i = 0; i < ms.length; i++) {
      if (typeof ms[i].rank === 'number' && isFinite(ms[i].rank)) return ms[i].rank;
    }
    return null;
  }

  function entryNewest(entry) {
    return members(entry).reduce(function (best, m) {
      var t = String(m.published || m.fetched || '');
      return t > best ? t : best;
    }, '');
  }

  // Newest leaves the entries as they are (newest first). Top puts the highest rank first;
  // a tie goes to the entry with the newest item shown, then to the lower group or item id.
  // Entries without a rank follow the ranked ones, newest first.
  function sortEntries(entries, sort) {
    if (sort !== 'top') return entries;
    return entries.map(function (e) {
      return { entry: e, rank: entryRank(e), newest: entryNewest(e), id: String(e.lead.group || e.lead.id) };
    }).sort(function (a, b) {
      var ra = a.rank !== null;
      var rb = b.rank !== null;
      if (ra !== rb) return ra ? -1 : 1;
      if (ra && a.rank !== b.rank) return b.rank - a.rank;
      if (a.newest !== b.newest) return a.newest < b.newest ? 1 : -1;
      return a.id < b.id ? -1 : (a.id > b.id ? 1 : 0);
    }).map(function (x) { return x.entry; });
  }

  // What the news list shows: group the (already filtered) items, order the entries, and
  // only then cut to `size` unless expanded, so Top looks at every entry, not only the
  // first page. Returns {entries, shown}.
  function pageOf(items, sort, expanded, size) {
    var entries = sortEntries(entriesOf(items), sort);
    return { entries: entries, shown: expanded ? entries : entries.slice(0, size) };
  }

  // "sort=top" in the query string chooses Top; anything else means Newest.
  function sortFromSearch(search) {
    return new URLSearchParams(search || '').get('sort') === 'top' ? 'top' : 'newest';
  }

  // The page's address for its state: {q, filter, source, sort, otherHash}. A search or a
  // chosen source goes in the query string (?q=isabelle&type=papers&source=afp&sort=top);
  // otherwise the type filter goes in the hash (#papers), after ?sort=top when Top is
  // chosen. otherHash is an anchor such as #sources, kept when no type filter is set.
  function buildUrl(pathname, s) {
    var top = s.sort === 'top';
    var filter = s.filter && s.filter !== 'all' ? s.filter : null;
    if (s.q || s.source) {
      var params = new URLSearchParams();
      if (s.q) params.set('q', s.q);
      if (filter) params.set('type', filter);
      if (s.source) params.set('source', s.source);
      if (top) params.set('sort', 'top');
      return pathname + '?' + params.toString();
    }
    return pathname + (top ? '?sort=top' : '') + (filter ? '#' + filter : (s.otherHash || ''));
  }

  return {
    entriesOf: entriesOf,
    sortEntries: sortEntries,
    pageOf: pageOf,
    sortFromSearch: sortFromSearch,
    buildUrl: buildUrl
  };
});
