// Run with: node --test infra/worker/test/  (Node 20+, no dependencies)
import { test } from "node:test";
import assert from "node:assert/strict";
import worker from "../src/index.js";

function withOrigin(impl, fn) {
  const real = globalThis.fetch;
  globalThis.fetch = impl;
  return fn().finally(() => { globalThis.fetch = real; });
}

const htmlReq = (extra = {}) => new Request("https://ai.example.com/", {
  headers: { accept: "text/html", ...extra },
});

test("passes through when the origin is up", () => withOrigin(
  async () => new Response("chat", { status: 200 }),
  async () => {
    const r = await worker.fetch(htmlReq());
    assert.equal(r.status, 200);
    assert.equal(await r.text(), "chat");
  }));

test("tunnel down (530) shows the offline page", () => withOrigin(
  async () => new Response("error 1033", { status: 530 }),
  async () => {
    const r = await worker.fetch(htmlReq());
    assert.equal(r.status, 503);
    assert.equal(r.headers.get("x-hub-offline"), "1");
    assert.match(await r.text(), /local AI is off/);
  }));

test("network error shows the offline page", () => withOrigin(
  async () => { throw new Error("boom"); },
  async () => {
    const r = await worker.fetch(htmlReq());
    assert.equal(r.status, 503);
    assert.match(r.headers.get("content-type"), /text\/html/);
  }));

test("API calls and probes get JSON, not HTML", () => withOrigin(
  async () => new Response("", { status: 502 }),
  async () => {
    const api = await worker.fetch(new Request("https://ai.example.com/api/chat", {
      method: "POST", headers: { accept: "application/json" }, body: "{}" }));
    assert.equal(api.status, 503);
    assert.equal((await api.json()).error.type, "hub_offline");
    const probe = await worker.fetch(htmlReq({ "x-hub-probe": "1" }));
    assert.match(probe.headers.get("content-type"), /json/);
  }));

test("app errors like 404/500 pass through untouched", () => withOrigin(
  async () => new Response("nope", { status: 500 }),
  async () => {
    const r = await worker.fetch(htmlReq());
    assert.equal(r.status, 500);
  }));
