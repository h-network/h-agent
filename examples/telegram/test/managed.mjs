// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Loaded only by managed.py. Forward loopback SDK calls, simulate Telegram.
import { readFileSync, writeFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";

const request = globalThis.fetch;
const root = process.env.HOME;
const round = process.env.H_AGENT_TOKEN && Number(readFileSync(root + "/round", "utf8"));
let sent = false;
globalThis.fetch = async (input, options) => {
  const url = new URL(input);
  if (url.hostname === "127.0.0.1") {
    writeFileSync(`${root}/port-${round}`, url.port);
    return request(input, options);
  }
  if (url.origin !== "https://api.telegram.org" || !url.pathname.startsWith("/bot123456789:OFFLINE_ONLY_")) {
    throw Error("Unexpected network request");
  }
  const method = url.pathname.split("/").pop();
  let result = true;
  if (method === "getUpdates") {
    if (sent) {
      await sleep(250, undefined, { signal: options.signal });
      result = [];
    } else {
      sent = true;
      result = [{
        update_id: round, message: {
          from: { id: 510 }, chat: { type: "private", id: 510 },
          text: `round-${round} [[say=reply-${round}]]`,
        },
      }];
    }
  } else if (method === "sendMessage") {
    result = { message_id: 77 };
  } else if (method === "editMessageText") {
    const body = JSON.parse(options.body);
    if (body.chat_id === 510 && body.message_id === 77 && body.reply_markup?.inline_keyboard?.length === 0) {
      writeFileSync(`${root}/reply-${round}`, body.text);
    }
  }
  return Response.json({ ok: true, result });
};
