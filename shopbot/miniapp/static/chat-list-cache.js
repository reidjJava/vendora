// Session memory only. A snapshot can speed up navigation, never authorize access.
const MAX_AGE_MS = 5 * 60 * 1000;

export class ChatListCache {
  constructor() { this.clear(); }

  clear() { this.shopId = null; this.snapshot = null; }

  read(shopId) {
    if (this.shopId !== shopId || !this.snapshot || Date.now() - this.snapshot.updatedAt >= MAX_AGE_MS) {
      this.clear();
      return null;
    }
    return structuredClone(this.snapshot);
  }

  save(shopId, snapshot) {
    this.shopId = shopId;
    this.snapshot = structuredClone(snapshot);
  }

  patch(shopId, id, changes) {
    if (!this.read(shopId)) return;
    const entry = this.snapshot.rows.find(([key]) => key === id);
    if (entry) entry[1] = {...entry[1], ...structuredClone(changes)};
  }
}
