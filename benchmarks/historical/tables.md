# Paired launcher measurements

Tokens per pass includes the input and output of all attempts, including failed and blocked runs. A dash means no attempts passed. [Method and caveats](README.md)

## 8B

| CLI | Launcher | Runs | Completed | Tool verified | Passed | Blocked runs | Repeat POSTs | Runs with repeats | Input | Output | Total | Tokens/pass |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| claude | historical | 9 | 9 | 9 | 3 | 0 | 0 | 0 | 92,657 | 811 | 93,468 | 31,156 |
| claude | lean | 9 | 9 | 9 | 3 | 0 | 0 | 0 | 55,994 | 829 | 56,823 | 18,941 |
| codex | historical | 9 | 9 | 9 | 3 | 0 | 0 | 0 | 160,786 | 666 | 161,452 | 53,817 |
| codex | lean | 9 | 6 | 6 | 2 | 3 | 0 | 0 | 87,641 | 597 | 88,238 | 44,119 |
| grok | historical | 9 | 9 | 9 | 3 | 0 | 0 | 0 | 341,541 | 4,876 | 346,417 | 115,472 |
| grok | lean | 9 | 9 | 9 | 3 | 0 | 0 | 0 | 42,541 | 1,038 | 43,579 | 14,526 |
| agy | historical | 9 | 9 | 9 | 3 | 0 | 0 | 0 | 176,578 | 798 | 177,376 | 59,125 |
| agy | lean | 9 | 9 | 9 | 3 | 0 | 0 | 0 | 26,610 | 792 | 27,402 | 9,134 |
| Three native routes | historical | 27 | 27 | 27 | 9 | 0 | 0 | 0 | 594,984 | 6,353 | 601,337 | 66,815 |
| Three native routes | lean | 27 | 24 | 24 | 8 | 3 | 0 | 0 | 186,176 | 2,464 | 188,640 | 23,580 |

Each task cell shows exact passes / attempts. Tool bytes are the median compact UTF-8 size of the first successful request containing tools in each run, after translation for agy.

| CLI | Launcher | Linux service | Junos export | Review | Tool bytes |
| --- | --- | ---: | ---: | ---: | ---: |
| claude | historical | 0/3 | 3/3 | 0/3 | 11,446 |
| claude | lean | 0/3 | 3/3 | 0/3 | 3,936 |
| codex | historical | 0/3 | 3/3 | 0/3 | 17,270 |
| codex | lean | 0/3 | 2/3 | 0/3 | 2,351 |
| grok | historical | 0/3 | 3/3 | 0/3 | 38,200 |
| grok | lean | 0/3 | 3/3 | 0/3 | 918 |
| agy | historical | 0/3 | 3/3 | 0/3 | 24,136 |
| agy | lean | 0/3 | 3/3 | 0/3 | 2,887 |

## 35B

| CLI | Launcher | Runs | Completed | Tool verified | Passed | Blocked runs | Repeat POSTs | Runs with repeats | Input | Output | Total | Tokens/pass |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| claude | historical | 9 | 9 | 9 | 8 | 0 | 0 | 0 | 122,299 | 10,687 | 132,986 | 16,623 |
| claude | lean | 9 | 9 | 9 | 7 | 0 | 0 | 0 | 68,318 | 11,776 | 80,094 | 11,442 |
| codex | historical | 9 | 7 | 9 | 7 | 0 | 0 | 0 | 164,749 | 8,581 | 173,330 | 24,761 |
| codex | lean | 9 | 7 | 9 | 7 | 0 | 0 | 0 | 93,573 | 7,621 | 101,194 | 14,456 |
| grok | historical | 9 | 7 | 9 | 6 | 0 | 0 | 0 | 228,203 | 8,256 | 236,459 | 39,410 |
| grok | lean | 9 | 7 | 9 | 7 | 0 | 0 | 0 | 43,298 | 7,272 | 50,570 | 7,224 |
| agy | historical | 9 | 9 | 9 | 5 | 0 | 0 | 0 | 209,318 | 9,379 | 218,697 | 43,739 |
| agy | lean | 9 | 9 | 9 | 6 | 0 | 0 | 0 | 30,951 | 7,732 | 38,683 | 6,447 |
| Three native routes | historical | 27 | 23 | 27 | 21 | 0 | 0 | 0 | 515,251 | 27,524 | 542,775 | 25,846 |
| Three native routes | lean | 27 | 23 | 27 | 21 | 0 | 0 | 0 | 205,189 | 26,669 | 231,858 | 11,041 |

Each task cell shows exact passes / attempts. Tool bytes are the median compact UTF-8 size of the first successful request containing tools in each run, after translation for agy.

| CLI | Launcher | Linux service | Junos export | Review | Tool bytes |
| --- | --- | ---: | ---: | ---: | ---: |
| claude | historical | 3/3 | 3/3 | 2/3 | 11,446 |
| claude | lean | 3/3 | 3/3 | 1/3 | 3,936 |
| codex | historical | 3/3 | 3/3 | 1/3 | 17,270 |
| codex | lean | 3/3 | 3/3 | 1/3 | 2,351 |
| grok | historical | 3/3 | 3/3 | 0/3 | 38,200 |
| grok | lean | 3/3 | 3/3 | 1/3 | 918 |
| agy | historical | 3/3 | 2/3 | 0/3 | 24,136 |
| agy | lean | 3/3 | 3/3 | 0/3 | 2,887 |
