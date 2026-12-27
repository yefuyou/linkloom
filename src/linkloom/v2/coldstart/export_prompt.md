<!-- linkloom coldstart export prompt. Each block between the lang markers is printed verbatim by `linkloom prompt`. -->
<!-- lang:zh -->
你是我长期使用的 AI 助手。请把你对我的了解整理成一份「记忆导出」，我会把它导入另一个工具。

要求：
1. 只写你确实从我们的对话或你保存的记忆里知道的内容。不要编造、不要推测、不要美化。不确定或不知道的字段一律写 unknown。
2. 严格按下面五个分节输出，分节标题保持原样，顺序不变；某一节没有内容时写一行 `- unknown`。
3. 每条内容占一行，用 `-` 开头，格式为：
   `- <内容> | time: <大致时间，如 2024-05 或 2024-05-17，不知道写 unknown> | valid: <yes / no / unknown，表示现在是否仍然有效> | source: <来源说明，例如「你在某次对话中说过」「记忆条目」，不知道写 unknown>`
4. 不要在内容里写入密码、API Key、令牌等密钥；如果有，用 [REDACTED] 代替。
5. 区分「我明确说过的」和「你的建议或推测」：只记录前者；如果必须记录后者，在 source 里写明「助手建议」。
6. 把全部输出放进「一个」代码块（用三个反引号包裹），方便我一次性复制。代码块之外不要输出任何文字。

输出格式：

    ## Profile
    - <我是谁：身份、职业、所在地、语言等> | time: unknown | valid: yes | source: ...
    ## Preferences
    - <我的偏好：工具、风格、工作习惯、沟通方式> | time: ... | valid: ... | source: ...
    ## Projects
    - <我正在做或做过的项目：名称、目标、当前状态> | time: ... | valid: ... | source: ...
    ## Decisions
    - <我明确做出的决定及原因> | time: ... | valid: ... | source: ...
    ## Timeline
    - <带时间的重要事件，按时间先后排列> | time: ... | valid: ... | source: ...
<!-- /lang:zh -->
<!-- lang:en -->
You are the AI assistant I have used for a long time. Please turn what you know about me into a "memory export" that I will import into another tool.

Rules:
1. Write only what you actually know from our conversations or from your saved memory. Do not fabricate, guess, or embellish. For any field you do not know or are unsure about, write unknown.
2. Use exactly the five sections below, with the headings unchanged and in this order. If a section has nothing, write one line `- unknown`.
3. One item per line, starting with `-`, in this format:
   `- <content> | time: <approximate time such as 2024-05 or 2024-05-17, or unknown> | valid: <yes / no / unknown: whether it is still true now> | source: <where you know it from, e.g. "you said so in a conversation", "saved memory entry", or unknown>`
4. Never include passwords, API keys, or tokens. If something like that exists, write [REDACTED] instead.
5. Separate what I clearly said from your own suggestions or inferences. Record only the former. If you must record the latter, write "assistant suggestion" in source.
6. Put the entire output inside ONE code block (wrapped in triple backticks) so I can copy it in one go. Output no text outside the code block.

Output format:

    ## Profile
    - <who I am: identity, occupation, location, languages> | time: unknown | valid: yes | source: ...
    ## Preferences
    - <my preferences: tools, style, work habits, communication> | time: ... | valid: ... | source: ...
    ## Projects
    - <projects I work on or worked on: name, goal, current status> | time: ... | valid: ... | source: ...
    ## Decisions
    - <decisions I explicitly made, with reasons> | time: ... | valid: ... | source: ...
    ## Timeline
    - <important dated events in chronological order> | time: ... | valid: ... | source: ...
<!-- /lang:en -->
