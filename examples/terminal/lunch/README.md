# Lunch planner

This is a small example of an app you can build with the [TypeScript SDK](../../../sdk/README.md).
The [browser client](lunch.js) sends only the new question when you switch
tools. The service supplies recent conversation history. The reply badges
show how many previous exchanges the service included.

Start [h-agent serve](../../../docs/middleware.md#start-the-service) in a disposable
workspace with a fresh token and scope. Keep the token private. A bearer can
authorize real CLI launches. Use a trusted environment. In another terminal,
from the repository root, build the SDK with Node.js 20+ and start the example.

```sh
(cd sdk && npm ci && npm run build)
public=$(mktemp -d)
cp -R sdk/dist/. "$public/"
cp examples/terminal/lunch/{index.html,lunch.css,lunch.js} "$public/"
python3 examples/web/serve.py --sdk "$public"
```

Open [the planner](http://127.0.0.1:8080/sdk/index.html) and enter your
temporary service token. Ask who is cheapest for 30 people, change the
headcount and save a reply. **Forget chat** removes the service conversation
from that scope. Stop the local servers with Ctrl+C.

## Record the browser example

Use the [local inference settings](../README.md#record-your-own) and a fresh output directory (`out=$(mktemp -d)`).

For the browser take, build the SDK as above, put Chromium on the machine,
then set `CHROMIUM_PATH` to its executable. The recorder starts and stops its
own isolated service and browser. It saves PNG frames and their timing in
`$out/frames`. It checks the three answers, the downloaded file, reopening
and forgetting the chat. A different model may answer differently.

```sh
npm install --prefix "$out" --ignore-scripts playwright-core@1.55.0
NODE_PATH="$out/node_modules" ./examples/terminal/lunch/record-browser.sh "$out"
```
