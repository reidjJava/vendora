const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const moduleURL = pathToFileURL(path.resolve(__dirname, "../../shopbot/miniapp/static/chat-list-cache.js"));

const snapshot = () => ({rows:[["chat",{id:"chat",buyer:"Buyer",unread:2}]],updatedAt:Date.now(),next:null});

test("chat list cache isolates stores and copies both saved and restored values", async () => {
  const { ChatListCache } = await import(moduleURL);
  const cache = new ChatListCache(), value = snapshot();
  cache.save(1,value);
  value.rows[0][1].buyer = "Changed input";
  const restored = cache.read(1);
  restored.rows[0][1].buyer = "Changed output";
  assert.equal(cache.read(1).rows[0][1].buyer,"Buyer");
  assert.equal(cache.read(2),null);
  assert.equal(cache.read(1),null);
});

test("navigation and local updates do not extend cache freshness", async t => {
  const { ChatListCache } = await import(moduleURL);
  let now = Date.now();
  t.mock.method(Date,"now",() => now);
  const cache = new ChatListCache();
  cache.save(1,snapshot());
  now += 4 * 60 * 1000;
  cache.patch(1,"chat",{unread:0});
  cache.save(1,{...cache.read(1),scrollTop:200});
  assert.equal(cache.read(1).rows[0][1].unread,0);
  now += 60 * 1000;
  assert.equal(cache.read(1),null);
});

test("cache invalidation prevents local updates from resurrecting old chats", async () => {
  const { ChatListCache } = await import(moduleURL);
  const cache = new ChatListCache();
  cache.save(1,snapshot());
  cache.clear();
  cache.patch(1,"chat",{unread:0});
  assert.equal(cache.read(1),null);
});
