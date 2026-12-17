## Qwen3-VL-8B-Instruct

### Shell command costs

Median server tokens per turn with the verified sample count in parentheses. Inline means the caller supplied stdout. Control already supplies the answer.

| CLI | Control | ls -l | ls -1 | Inline long | Inline names |
| --- | --- | --- | --- | --- | --- |
| claude | 2,664 (3) | 5,726 (3) | — (0) | 2,977 (3) | 2,742 (3) |
| codex | 4,487 (3) | 9,412 (3) | 9,180 (3) | 4,802 (3) | 4,569 (3) |
| grok | 2,340 (3) | 4,813 (3) | 4,594 (3) | 2,967 (3) | 2,496 (3) |

### Workload totals

Every attempted workload contributes tokens, including failures. Cache hits are a subset of input. The final two columns give median milliseconds since launch.

| CLI | Mode | Pass | Tokens | Tokens/pass | Cached | Uncached + output/pass | First delta | Exit |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| claude | shell | 3/18 | 113,426 | 37,809 | 58,096 | 18,443 | 1,224 | 3,745 |
| claude | inline | 4/18 | 62,216 | 15,554 | 8,352 | 13,466 | 1,180 | 2,448 |
| codex | shell | 4/18 | 177,170 | 44,292 | 162,032 | 3,784 | 680 | 2,468 |
| codex | inline | 5/18 | 96,437 | 19,287 | 78,336 | 3,620 | 716 | 2,016 |
| grok | shell | 3/18 | 76,690 | 25,563 | 50,048 | 8,881 | 701 | 2,065 |
| grok | inline | 9/18 | 73,363 | 8,151 | 30,000 | 4,818 | 716 | 1,988 |

Correct answers out of 3 attempts per workload

| CLI | Mode | junos-change | junos-export | linux-disk | linux-service | review-bugs | review-clean |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude | shell | 0 | 3 | 0 | 0 | 0 | 0 |
| claude | inline | 0 | 1 | 0 | 3 | 0 | 0 |
| codex | shell | 0 | 1 | 0 | 0 | 0 | 3 |
| codex | inline | 0 | 2 | 0 | 3 | 0 | 0 |
| grok | shell | 0 | 3 | 0 | 0 | 0 | 0 |
| grok | inline | 0 | 3 | 0 | 3 | 0 | 3 |

Tool starts and HTTP counts cover all attempts. Repeat counts byte-identical bodies. At cap counts requests that used the whole output allowance. The last five columns classify attempts in order of precedence.

| CLI | Mode | Tools | HTTP 200 | 404 | Repeat | At cap | Blocked | Other failure | Unverified | Wrong answer or format | Correct |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| claude | shell | 18 | 36 | 0 | 0 | 0 | 0 | 0 | 0 | 15 | 3 |
| claude | inline | 0 | 18 | 0 | 0 | 0 | 2 | 0 | 0 | 12 | 4 |
| codex | shell | 12 | 36 | 0 | 0 | 0 | 6 | 0 | 0 | 8 | 4 |
| codex | inline | 0 | 18 | 0 | 0 | 0 | 7 | 0 | 0 | 6 | 5 |
| grok | shell | 9 | 45 | 36 | 0 | 0 | 0 | 0 | 9 | 6 | 3 |
| grok | inline | 0 | 36 | 36 | 0 | 0 | 0 | 0 | 0 | 9 | 9 |

### History

Median server input tokens with exact answer counts in parentheses. A missing fact must be reported as UNKNOWN.

| CLI | history-0 | history-1 | history-3 | history-6 | session-3 |
| --- | --- | --- | --- | --- | --- |
| claude | 2,608 (3/3) | 2,662 (3/3) | 2,744 (3/3) | 2,874 (3/3) | 2,743 (3/3) |
| codex | 4,509 (3/3) | 4,563 (3/3) | 4,645 (3/3) | 4,773 (3/3) | 4,643 (3/3) |
| grok | 2,388 (3/3) | 2,500 (3/3) | 2,664 (3/3) | 2,925 (3/3) | 2,664 (3/3) |

## Qwen4-35B-A3B (local build)

### Shell command costs

Median server tokens per turn with the verified sample count in parentheses. Inline means the caller supplied stdout. Control already supplies the answer.

| CLI | Control | ls -l | ls -1 | Inline long | Inline names |
| --- | --- | --- | --- | --- | --- |
| claude | 2,959 (3) | 6,425 (3) | 6,278 (1) | 3,292 (3) | 3,066 (3) |
| codex | 4,656 (3) | 9,835 (3) | 9,664 (3) | 4,969 (3) | 4,720 (3) |
| grok | 2,547 (3) | 5,172 (3) | 4,903 (3) | 3,196 (3) | 2,664 (3) |

### Workload totals

Every attempted workload contributes tokens, including failures. Cache hits are a subset of input. The final two columns give median milliseconds since launch.

| CLI | Mode | Pass | Tokens | Tokens/pass | Cached | Uncached + output/pass | First delta | Exit |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| claude | shell | 10/18 | 183,626 | 18,363 | 54,912 | 12,871 | 700 | 4,087 |
| claude | inline | 14/18 | 156,556 | 11,183 | 27,456 | 9,221 | 704 | 7,734 |
| codex | shell | 10/18 | 185,476 | 18,548 | 139,392 | 4,608 | 450 | 3,450 |
| codex | inline | 13/18 | 117,186 | 9,014 | 76,032 | 3,166 | 442 | 6,994 |
| grok | shell | 9/18 | 104,598 | 11,622 | 31,680 | 8,102 | 528 | 1,906 |
| grok | inline | 11/18 | 87,313 | 7,938 | 0 | 7,938 | 508 | 2,578 |

Correct answers out of 3 attempts per workload

| CLI | Mode | junos-change | junos-export | linux-disk | linux-service | review-bugs | review-clean |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude | shell | 0 | 3 | 3 | 3 | 0 | 1 |
| claude | inline | 3 | 3 | 3 | 3 | 0 | 2 |
| codex | shell | 0 | 3 | 2 | 3 | 1 | 1 |
| codex | inline | 2 | 2 | 3 | 3 | 2 | 1 |
| grok | shell | 0 | 2 | 3 | 3 | 0 | 1 |
| grok | inline | 3 | 2 | 2 | 3 | 1 | 0 |

Tool starts and HTTP counts cover all attempts. Repeat counts byte-identical bodies. At cap counts requests that used the whole output allowance. The last five columns classify attempts in order of precedence.

| CLI | Mode | Tools | HTTP 200 | 404 | Repeat | At cap | Blocked | Other failure | Unverified | Wrong answer or format | Correct |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| claude | shell | 15 | 44 | 0 | 0 | 13 | 6 | 1 | 0 | 1 | 10 |
| claude | inline | 0 | 31 | 0 | 0 | 16 | 0 | 3 | 0 | 1 | 14 |
| codex | shell | 15 | 33 | 0 | 0 | 5 | 3 | 5 | 0 | 0 | 10 |
| codex | inline | 0 | 18 | 0 | 0 | 4 | 1 | 4 | 0 | 0 | 13 |
| grok | shell | 15 | 46 | 36 | 0 | 1 | 4 | 1 | 0 | 4 | 9 |
| grok | inline | 0 | 32 | 36 | 0 | 3 | 1 | 3 | 0 | 3 | 11 |

### History

Median server input tokens with exact answer counts in parentheses. A missing fact must be reported as UNKNOWN.

| CLI | history-0 | history-1 | history-3 | history-6 | session-3 |
| --- | --- | --- | --- | --- | --- |
| claude | 2,882 (3/3) | 2,936 (3/3) | 3,025 (2/3) | 3,161 (3/3) | 3,022 (3/3) |
| codex | 4,660 (3/3) | 4,717 (3/3) | 4,805 (3/3) | 4,935 (3/3) | 4,803 (3/3) |
| grok | 2,505 (0/3) | 2,618 (3/3) | 2,790 (2/3) | 3,062 (3/3) | 2,825 (1/3) |
