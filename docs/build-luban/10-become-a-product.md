# 第 10 章　给引擎装上方向盘

## 一、两个用户，两种要求

Luban 的本事做得差不多了，现在来了两个用户。

第一个整天泡在终端里。他要的是：敲一个命令就开聊，文字一个一个往外蹦，遇到危险命令，按一个键就能答复。

第二个更习惯用浏览器。他要的是：左边能看到历史会话，中间聊天，点一点就能换模型。

两个人用的是同一个 Luban，却要两张完全不同的脸。

最直接的做法，是先写一个终端版，再照着写一个网页版。可是想一想，以后要加一个新命令，得写两遍；修一个问题，得改两处；总有一天，会忘了其中一处。

所以这一章的需求，其实只有一句话：**一个引擎，两张脸，而且以后还能再加第三张。**

## 二、把需求拆开

要做到这一点，得先弄清楚，界面和引擎之间，到底有哪些来往。

从引擎到界面，是**展示**：模型说了一段话，调用了一个工具，这一轮结束了。界面要及时知道。

从界面到引擎，是**操作**：发一句话，撤销一步，换个模型，停下来。

还有一种比较特殊，是**一问一答**：引擎要执行危险的命令，得停下来，等界面给一个答复。

三种来往，对应三个问题。

第一，**引擎怎么告诉界面发生了什么？**

第二，**同一个操作，怎么只写一遍？**

第三，**网页和终端有什么本质的不同？** 终端只有一个人用，网页可能同时开着好几个标签页。

验收标准是：引擎的代码里，不出现任何和终端、网页有关的东西；同一个命令，在两边的效果一样；加一张新的脸，不用改引擎。

## 三、说一种大家都懂的语言

先看第一个问题。引擎怎么告诉界面，发生了什么？

一种做法，是引擎自己把内容打印出来。终端里没问题，可是网页怎么办？引擎打印的字，浏览器是看不见的。

另一种做法，是把 LangGraph 的原始输出直接交给界面。可这些数据很复杂，两个界面都得各自解析一遍。更麻烦的是，哪天框架升级，格式变了，两边都得跟着改。

Luban 的做法，是在中间定一种简单的语言，叫**事件**。引擎不关心谁在听，它只管说：有一段新的文字，开始用一个工具，工具有结果了，这一轮结束了。界面听到了，各自决定怎么展示。

```mermaid
flowchart LR
    L["LangGraph<br/>复杂的原始数据"] --> R["运行时<br/>翻译成事件"]
    R --> T["终端<br/>打印出来"]
    R --> W["网页<br/>发给浏览器"]
    R -.-> X["以后的新界面"]
```

这就像电视台和电视机。电视台只管把节目发出来，不管你家的电视是大是小。只要信号的格式是统一的，换哪一台都能看。

复杂的东西，全挡在运行时里面。外面看到的，永远是那几种简单的事件。

## 四、划分模块

先看事件，谁会用到它？引擎要发，所有的界面都要收，所以它要放在运行时里，界面依赖它，它不依赖任何界面。

再看操作，也就是以斜杠开头的命令。它由用户触发，两个界面都要用，所以也放在运行时里。

剩下的，才是各个界面自己的事，放在入口层：终端怎么画，网页怎么传。

```mermaid
flowchart TD
    C["终端"] --> K["斜杠命令"]
    W["网页"] --> K
    C --> R["运行时：跑一轮对话"]
    W --> R
    K --> R
    R -- 事件 --> C
    R -- 事件 --> W
```

```text
luban/
├── runtime/events.py     事件
├── runtime/commands.py   斜杠命令
├── cli/repl.py           终端
└── web/server.py         网页
```

有一个简单的标准，可以帮你判断一段代码该放在哪。问自己：如果明天要做一个手机版，这段代码还用得上吗？用得上的放运行时，用不上的放界面。

## 五、详细设计：要写哪些类和函数

| 验收标准 | 由谁负责 | 输入 → 输出 |
|---|---|---|
| 引擎不知道界面 | 七个事件类 | 发生的事 → 一个数据对象 |
| 命令两边效果一样 | `dispatch_slash_command()` | 用户输入 → `SlashCommandResult` |
| 终端能用 | `run_repl()` | 用户输入 → 屏幕输出 |
| 网页能用 | `create_web_app()` | 运行时 → 网页服务 |
| 同一会话不打架 | `WebSessionManager.handle_chat()` | 聊天编号、文字 → 回答 |
| 事件能传到浏览器 | `_serialize_event()` | 事件 → 名字和数据 |

```mermaid
classDiagram
    class RuntimeEvent {
        TextDelta
        ToolCallStart
        ToolCallResult
        ApprovalRequired
        StatusNotice
        TurnCompleted
        TurnError
    }
    class dispatch_slash_command {
        函数
    }
    class SlashCommandResult {
        +handled
        +output
        +new_thread_id
        +pinned_skills
        +forwarded_prompt
        +clear_screen
    }
    class CommandRuntimeProtocol {
        约定
        +switch_model(spec)
        +undo_last_turn(thread_id)
        +compress_thread(thread_id)
        +cancel_turn(thread_id)
    }
    class AgentSessionRuntime
    class WebSessionManager {
        -_routes
        -_locks
        +resolve_thread_id(chat_id)
        +handle_chat(chat_id, text, on_event)
    }
    AgentSessionRuntime ..|> CommandRuntimeProtocol : 满足
    AgentSessionRuntime ..> RuntimeEvent : 发出
    dispatch_slash_command ..> CommandRuntimeProtocol : 通过约定操作运行时
    dispatch_slash_command ..> SlashCommandResult : 返回
    WebSessionManager --> AgentSessionRuntime : 使用
```

图里有一个特别的类，`CommandRuntimeProtocol`，它没有任何实现，只是一份约定：谁想让斜杠命令来操作，就得有这些方法。

为什么不让命令直接依赖运行时？有两个原因。一是运行时本来就要调用命令，命令再反过来依赖运行时，两个文件就互相引用，绕成了一个圈。二是约定里列出来的，就是命令需要的全部能力，一眼就能看清楚，不用去翻运行时那一大坨代码。

### 事件类的设计要求

1. 只读，创建后不能改，因为它会被传给很多人。
2. 只描述发生了什么，不带任何显示相关的内容。
3. 同一次工具调用的开始和结果，用编号关联。
4. 一轮正常结束，最后一定有一个“完成”。

### 函数一：dispatch_slash_command

```python
# luban/runtime/commands.py
async def dispatch_slash_command(
    runtime: CommandRuntimeProtocol, thread_id: str, raw_input: str,
) -> SlashCommandResult: ...
```

1. 不是斜杠开头，返回“没处理”，交还给调用者。
2. 大小写不敏感。
3. 内置命令优先于技能。
4. 不认识的命令，要明确告诉用户，不能当成普通的话发给模型。
5. 自己不显示任何东西，只返回结果。

第四条值得说一句。用户把“撤销”拼错了一个字母，如果当成普通的话发出去，模型会一本正经地讨论这个奇怪的单词，钱也花了。所以要挡住。

### 类：WebSessionManager

它有两个内部状态：一张对照表，从聊天编号找到会话编号；一组锁，每个聊天一把。

为什么要有两个编号？因为用户新建会话时，浏览器里的聊天窗口还是那一个，但背后的会话要换成新的。中间隔一张表，换的时候只改表，浏览器不用知道。

对 `handle_chat` 的要求：

1. 停止命令，不排队。
2. 同一个聊天，一次只跑一轮。
3. 拿到锁以后，重新查一次会话编号。
4. 命令说要换会话，就更新对照表。
5. 命令说不用问模型，就直接返回它的输出。
6. 命令给了一段话，就用这段话去问模型。

## 六、逐个模块，从设计到实现

### 事件：越少越好

设计事件的时候，要克制。事件越多，每一个新界面要处理的就越多。所以只问一个问题：界面要把对话展示清楚，最少需要知道什么？

要显示文字，所以有“新的文字”。要显示它在干什么，所以有“工具开始”和“工具结果”。要提醒用户，所以有“状态通知”。要知道什么时候结束，所以有“完成”和“出错”。再加上一个“需要审批”。一共就七种。

```python
# luban/runtime/events.py（节选）
@dataclass(frozen=True, slots=True)
class ToolCallStart:
    """Notification that the model issued a tool invocation."""
    name: str
    args: dict[str, Any]
    call_id: str

@dataclass(frozen=True, slots=True)
class TurnCompleted:
    thread_id: str
    final_text: str
    stop_reason: str = "completed"
    ...
```

每一种事件，就是一个很小的数据类，一旦创建就不能修改。你看工具开始这个事件，里面有工具的名字、参数，还有一个编号。为什么要编号？因为模型可能同时调用好几个工具，结果回来的先后顺序不一定，有了编号，界面才知道哪个结果是谁的。

再看完成这个事件，里面有一个停止原因。第 7 章讲过，熔断、超时，都是一种正常的结束方式，这里就是它们传给界面的地方。

### 界面听事件：同一件事，两种说法

有了事件，界面要做的就很简单了：来了一个事件，看看是哪一种，决定怎么展示。

终端收到一段文字，就直接打印：

```python
# luban/cli/repl.py（节选）
if isinstance(event, TextDelta):
    if direct_tty:
        click.echo(event.text, nl=False)
        sys.stdout.flush()
elif isinstance(event, ToolCallStart):
    _flush_newline()
    args_text = _summarize_args(event.args)
    emit_line(f"[tool:start] {event.name}({args_text})")
```

网页收到同样的事件，则是变成一个名字，加上一份数据，再发给浏览器：

```python
# luban/web/server.py，_serialize_event（节选）
if isinstance(event, TextDelta):
    return "delta", {"text": event.text}
if isinstance(event, ToolCallStart):
    return "tool_start", {"name": event.name, "args": event.args, "call_id": event.call_id}
```

把这两段放在一起看，你就明白“一个引擎，两张脸”是什么意思了。事件一模一样，只是说法不同。

### 斜杠命令：返回“该做什么”，而不是“去做”

接着看操作。怎么让一个命令，在两边都能用？

拿“新建会话”来说。终端要做的，是换一个编号，也许再清一下屏幕。网页要做的，是更新编号的记录，再通知浏览器。两边的动作不一样，那命令的代码该怎么写呢？

秘诀是：**命令自己不动手，只返回一个结果，说明接下来该做什么。**

```python
# luban/runtime/commands.py（节选）
@dataclass(frozen=True, slots=True)
class SlashCommandResult:
    handled: bool
    output: str = ""                          # 要显示的文字
    new_thread_id: str | None = None          # 要换到哪个会话
    pinned_skills: list[str] | None = None    # 要点名哪些技能
    forwarded_prompt: str | None = None       # 要发给模型的话
    clear_screen: bool = False                # 要不要清屏
```

要显示什么文字，要不要换会话，要不要点名技能，要不要把一段话发给模型。命令把这些都填好，界面拿到以后，按自己的方式去做。

注意“要发给模型的话”这一项，前面已经用过它了。第 9 章的评审命令，自己什么都没干，就是填了这一项，把用户的一个斜杠，变成了一段完整的提示词。第 6 章的技能点名，填的是“点名哪些技能”。

要加一个新命令，有两处要登记。一处是分发表，告诉程序这个命令由谁处理；另一处是目录，用来显示帮助和自动补全。只登记一处也不会报错：只加分发表，命令能用，但帮助里看不到；只加目录，帮助里有，一用却提示未知命令。

### 一个命令，从输入到执行

把上面的结果类，和分发表连起来，看看用户输入斜杠以后，到底发生了什么：

```python
# luban/runtime/commands.py，dispatch_slash_command（节选）
handler = _BUILTIN_COMMANDS.get(cmd)
if handler is not None:
    return await handler(runtime, thread_id, arg)

skill_names = {item["name"]: item for item in runtime.discover_skills()}
if cmd in skill_names:
    if arg:
        return SlashCommandResult(
            handled=True,
            output=f"本轮已 Pin 注入技能 '{cmd}'。",
            pinned_skills=[cmd],
            forwarded_prompt=arg,
        )
```

先查内置命令，有就交给它。没有，再看看是不是某个技能的名字。都不是，才说不认识。

这个先后顺序是有意的。假如有人建了一个技能，名字恰好叫“停止”。如果先查技能，那么用户喊停的时候，就停不下来了。内置的优先，就不会被抢走。反过来说，如果你建的技能怎么点都没反应，也可以先看看，是不是和内置命令重名了。

还有一个细节，技能的清单是每次都重新去磁盘上找的，而不是启动时读一次就记住。所以刚刚建好的技能，马上就能点名。第 6 章说“新建的技能当场可用”，靠的就是这里。

### 一共有哪些命令

机制说完了，看看现在都有哪些命令。一共十八条，按用途分一分，就很好记：

| 用途 | 命令 | 做什么 | 回看 |
|---|---|---|---|
| 管会话 | `/new`、`/clear`、`/resume` | 开新的、开新的并清屏、回到旧的 | 第 4 章 |
| 后悔药 | `/undo`、`/retry`、`/stop` | 撤销、撤销后重来、停下 | 第 1、4 章 |
| 换设置 | `/model`、`/mode` | 换模型、换审批模式 | 第 1、3 章 |
| 看状态 | `/status`、`/context`、`/usage` | 运行状态、上下文、花费 | 第 5 章 |
| 管知识 | `/memory`、`/skills`、`/init` | 记忆、技能、生成项目规矩 | 第 5、6 章 |
| 干活 | `/review`、`/compact` | 评审改动、压缩对话 | 第 8、9 章 |
| 其他 | `/help`、`/exit` | 帮助、退出 | |

把这张表和前面的结果类对照一下，会发现它们其实只有三种做法。`/usage`、`/status` 这些，只填“要显示的文字”。`/new`、`/resume` 这些，填“要换到哪个会话”。`/init`、`/review`、`/retry` 这些，填“要发给模型的话”，让模型去干活。

第三种最值得留意。`/init` 看起来是个很大的功能，要读懂整个项目，再写出一份项目规矩，可它的代码只有几行：准备一段提示词，交给模型。能让模型做的事，就写成一段话，不要写成一段程序。

这里面有一条比较特殊，`/exit` 只属于终端，由终端自己处理，所以它只出现在帮助里，不在分发表里。网页嘛，关掉就是了。

### 嘴不停，手也不停：终端怎么边跑边收

早先的终端，是一问一答：它干活的时候，你只能看着。可一轮活可能要跑十几分钟，中间想起一句话，总不能先拿纸记下来吧。

所以要让两件事同时进行：一边跑，一边收你的输入。办法是一个**队列**，加一个在后台专门干活的工人：

```python
# luban/cli/repl.py，_turn_worker（节选）
while not shutdown_requested:
    if not queued_inputs:
        worker_busy = False
        queue_event.clear()
        await queue_event.wait()       # 没活了，睡着等
        continue
    worker_busy = True
    next_item = queued_inputs.popleft()
    await _execute_input(next_item)    # 取一条，干一条
```

你敲下的每一句话，都先进队列，再叫醒工人。工人一条一条地取，前一条没干完，后一条就等着。输入和干活，谁也不耽误谁。

有几个命令不能排队，比如换模型、恢复会话，它们要弹出菜单让你选。活干到一半，换了会话，后面的话该算谁的？所以忙的时候，直接请你稍等。

再说停下来。按一次 Ctrl+C，是客气地取消：请运行时停下，该修补的修补，会话还能接着用。可万一它卡在某个工具里，怎么都不理你呢？再按一次，就直接退出程序。第一次给它收拾的机会，第二次就不等了。

### 不聊天的时候，也能管它

有些事，犯不着打开对话。看看配置，装个技能，翻翻历史，在命令行里敲一句就够了：

| 命令 | 能做什么 |
|---|---|
| `luban config` | 初始化、查看、修改配置 |
| `luban tools` | 看看有哪些工具，哪些没开 |
| `luban skills` | 列出、查看、安装、卸载技能 |
| `luban sessions` | 列出、搜索、查看历史会话 |

它们都很薄，参数一接，就转给前面几章做好的模块。其中查看配置的那个，会先把像密钥的内容遮住再显示，免得你截图发给别人。

还有 `luban run`，只跑一轮就退出，常写在脚本里。脚本要的是干净的回答，可你又想看到它用了什么工具。怎么两全？程序其实有两个出口，一个叫标准输出，一个叫标准错误。回答走前一个，工具和状态走后一个：

```bash
luban run "用一句话介绍这个项目" > intro.txt
```

这样，文件里只有回答，过程照样显示在屏幕上。

### 网页的难处：人多了

最后看第三个问题，网页和终端有什么不同。

终端是一个人，一个会话，一轮一轮来。网页呢？你可以开三个标签页，同时聊三件事。还有可能，在同一个标签页里，上一句还没回答完，又发了一句。

第一种情况，三个会话一起跑，没有关系，它们的编号不同，状态是隔离的。

第二种情况就麻烦了。同一个会话，两轮同时在跑，都在往同一份状态里写，一定会乱。所以要给每个聊天窗口配一把锁。完整的处理过程是这样，标号对应前面的六条要求，锁在第②处：

```python
# luban/web/server.py，WebSessionManager.handle_chat（节选）
if stripped.lower() == "/stop":                                   # ①
    res = await self.runtime.handle_slash_command(thread_id, stripped)
    return thread_id, res.output

async with self._lock_for(chat_id):                               # ②
    thread_id = self.resolve_thread_id(chat_id)                   # ③
    prompt_to_run: str | None = stripped
    pinned_skills: list[str] | None = None
    if stripped.startswith("/"):
        cmd_res = await self.runtime.handle_slash_command(thread_id, stripped)
        if cmd_res.handled:
            if cmd_res.new_thread_id is not None:                 # ④
                self.set_thread_id(chat_id, cmd_res.new_thread_id)
                thread_id = cmd_res.new_thread_id
            if cmd_res.pinned_skills:
                pinned_skills = list(cmd_res.pinned_skills)
            if cmd_res.forwarded_prompt is None:                  # ⑤
                return thread_id, cmd_res.output
            prompt_to_run = cmd_res.forwarded_prompt              # ⑥
    completed = await self.runtime.run_turn(
        thread_id, prompt_to_run or "", on_event=on_event, pinned_skills=pinned_skills,
    )
    return thread_id, completed.final_text
```

同一个聊天的请求，排队一个一个来；不同聊天的，互不影响。

可是请看第①处，停止命令被单独拎了出来，放在了锁的外面。为什么？

想一想，用户什么时候会喊停？正是前一轮还在跑的时候。而这时，锁在前一轮的手里。如果停止命令也去排队，就得等前一轮跑完才轮到它，那还停什么呢？

加锁的时候，一定要想清楚：有没有哪个操作，恰恰是要打断拿着锁的那个人。

### 锁后面，为什么又查了一遍

再仔细看看刚才那段代码，会发现一个奇怪的地方。查会话编号的那一行，锁外面做过一次，拿到锁以后，第③处又做了一次。

这不是重复了吗？并没有。

设想用户连发两条消息，第一条是“新建会话”，第二条是“你好”。第二条先在外面查到了会话编号，然后排队等锁。等它排到的时候，第一条已经执行完了，会话编号早就换了新的。如果还拿着之前查到的那个，“你好”就会发到旧的会话里去。

所以拿到锁以后，一定要重新查一遍。等待期间，世界可能已经变了。凡是“先查再等”的代码，等完都得重查，这是写并发程序的一条铁律。

这就是网页这一侧的全部核心。请数一数，里面有没有关于模型、工具、记忆的任何东西？一个字也没有。界面做得越薄，说明引擎的边界切得越干净。

### 一边生产，一边发送

最后看看事件是怎么推送到浏览器的。

浏览器希望的是，有一点就发一点。可是运行时的用法，是请它跑一轮，跑完才返回。一个要细水长流，一个要一口气跑完，怎么接到一起？

中间放一根管子。一头，运行时在后台跑，每发生一件事，就往管子里放一个事件；另一头，网页服务不停地从管子里取，取到一个，就发一个。

```mermaid
flowchart LR
    R["运行时<br/>在后台跑"] -- 放进去 --> Q["管子"] -- 取出来 --> S["网页服务<br/>推送给浏览器"]
```

```python
# luban/web/server.py，chat_endpoint（节选）
while True:
    item = await queue.get()
    if item is None:
        break
    ev_name, payload = item
    yield f"event: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
```

问题是，取的那一头，怎么知道已经取完了？管子空了，可能是结束了，也可能只是运行时还在想。所以要约定一个暗号：放进去一个空值，就代表“没有了”。

这个暗号，必须保证无论如何都会放进去。运行时正常结束，要放；中途出错，也要放。不然另一头就会一直等下去，浏览器上的圈就一直转。所以它被写在了收尾的地方，不管前面发生了什么，都会执行。

还有一种情况。有的斜杠命令，比如查看帮助，根本没有请模型，也就没有“完成”这个事件。可浏览器还在等它。所以最后要补一个：看看有没有发过完成，没有，就自己补上一条。

### 浏览器里，文件怎么递过来

在终端里，用 @ 就能指给它看一个文件。网页上，文件可能在你的电脑里，却不在项目里，这就要靠上传。

上传的内容，会用一对标签包起来，附在这句话后面，和第 2 章的 @ 是同一个思路。只是要多想一步：上传的人可不管你的上下文有多大。所以一次最多十个文件，每个最多取一万二千字，加起来不超过三万六千字，多出来的截断，并且写明截掉了多少。

### 刷新页面，聊天还在

前面说过，聊天窗口和会话编号之间，隔着一张对照表。

这张表如果只放在内存里，服务一重启，窗口就找不到自己的会话了。所以 `WebSessionManager` 每改一次，就存一次盘。

### 给你看，但不全给你看

设置页上，可以管理第 6 章的外部服务。这些服务的配置里，常常带着密钥。页面要显示配置，可密钥又不能发到浏览器上。

于是发出去之前，先把像密钥的那几项，换成三个星号。麻烦来了：用户改了网址，点了保存，浏览器就把三个星号原样送了回来。照着存，真正的密钥就被星号盖掉了。

```python
# luban/web/web_ui.py，_restore_redacted_mapping（节选）
for k, v in submitted.items():
    if v == _REDACTED_PLACEHOLDER and k in prev:
        out[k] = prev[k]       # 还是星号，说明没改过，用原来的
    else:
        out[k] = v
```

收到星号，就知道用户没动过它，换回原来的值。

### 大门，要不要上锁

网页还有一个终端没有的问题：谁都能敲门。

终端在你自己的电脑上，坐在键盘前的就是你。网页不一样，它是一个服务，只要连得上这个地址，就能跟 Luban 说话。而 Luban 会改文件，会执行命令。也就是说，让陌生人连上，等于把电脑交给了他。

有两道门。

第一道，**默认只听自己**。服务默认监听的地址是 127.0.0.1，意思是只有这台电脑自己连得上，别人在网络上根本看不见它。

第二道，**设一个口令**。如果你确实想从别的电脑连过来，就在环境变量里设一个口令，比如 `LUBAN_WEB_TOKEN`。注意，它和前面一直说的密钥不是一回事：密钥是 Luban 拿去调用大模型服务的，口令是别人连进 Luban 网页时要出示的。设了以后，每个接口被调用之前，都要先核对：

```python
# luban/web/server.py，_verify_auth（节选）
if not expected_token:
    return                                  # 没设口令，直接放行
if not authorization or not authorization.startswith("Bearer "):
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, ...)
provided = authorization.removeprefix("Bearer ").strip()
if not secrets.compare_digest(provided, expected_token):
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, ...)
```

请看比较口令的那一行，为什么不直接用两个等号？

因为两个等号是从头往后比的，一遇到不同就停下。猜对的字越多，比较花的时间就越长一点点。有心人反复去试，量这一点点时间差，就能一个字一个字地把口令猜出来。而这个专门的函数，不管对了几个字，花的时间都一样。比较密码，永远用专门的函数。

### 日志里，也别说漏嘴

除了大门，还有一扇容易忘记关的窗户：日志。

程序出错了，会把详细的经过写进日志，好让人查问题。可是错误的经过里，常常就带着密钥。比如连接失败，报错里会把请求的内容原样抄一遍。过几天，你在网上提问，顺手把日志贴了出去，密钥就公开了。

所以写日志之前，要先把密钥涂掉。怎么认出哪些是密钥？用两个办法。

一个办法，是**对着名单找**。密钥文件里有哪些密钥，我们是知道的，在日志里找到一模一样的，就涂掉。

另一个办法，是**看长相**。许多厂商的密钥，开头都是固定的几个字母，长得像，就涂掉。这能对付名单上没有的。

```python
# luban/config/loader.py
def redact_secrets(text: str, extra_secrets: Sequence[str] = ()) -> str:
    result = text
    for secret in sorted((s for s in extra_secrets if s and len(s) >= 4), key=len, reverse=True):
        result = result.replace(secret, "[REDACTED]")      # 对着名单找
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)          # 看长相
    return result
```

注意名单是从长到短排的。为什么？假如一个密钥是 abcd，另一个是 abcdefgh。先涂短的，长的那个就变成了“已涂掉 efgh”，后半截露在了外面。先涂长的，就不会有这个问题。

还有一处细节。涂抹放在哪里做？最容易想到的，是在记录日志的那一刻，把消息过一遍。可是程序出错时的那一大段经过，是更晚的时候才拼上去的，这时消息早就涂完了。所以要放在最后一步，整段文字都拼好、正要写进文件的时候，再从头到尾涂一遍。

**涂抹密钥，要守在最后的出口。** 出口只有一个，前面不管从哪里漏进来，都会在这里被拦住。

日志一共有两份，都在 `~/.luban/logs` 里。`agent.log` 什么都记，`errors.log` 只记警告和错误。出了问题，先看后面那份，短得多。

## 七、跟着一次点击走一遍

用户在网页里输入：帮我看看这个项目。点击发送。

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant S as 网页服务
    participant R as 运行时
    B->>S: 发送消息
    S->>S: 拿到这个会话的锁
    S->>R: 跑一轮对话
    loop 直到结束
        R-->>S: 事件
        S-->>B: 翻译后推送
    end
    R-->>S: 完成
    S-->>B: 完成，附带耗时和停止原因
```

网页服务收到消息，先拿到这个会话的锁，然后请运行时跑一轮。运行时每发生一件事，就发出一个事件；网页服务把它翻译一下，立刻推送给浏览器。浏览器一边收，一边往页面上写字。

如果换成终端呢？从运行时往上，一个字都不用改，只是事件最后变成了屏幕上的文字。

以后想改东西：想加一个命令，去斜杠命令；想让界面多知道一件事，加一种事件，再让两个界面各自处理；想改样子，只动对应的界面。

## 八、怎么证明它是对的

我们不打开浏览器，直接向网页服务发一个请求，再看它推送了什么：

```python
# tests/integration/test_web_ui.py（节选）
# test_web_chat_sse_done_telemetry
res = client.post(
    "/v1/chat",
    json={"chat_id": "web-sse", "text": "Hello", "stream": True},
)
...
assert done_payload["text"] == "Hello telemetry"
assert done_payload["stop_reason"] == "completed"
```

发一句你好，最后收到了完成的事件，里面有完整的回答和停止的原因。这说明，从运行时到网页，这条路是通的。

```bash
.venv/bin/pytest -q tests/integration/test_web_ui.py -k sse_done
```

密钥有没有涂干净，也有测试守着，连程序报错的那一大段经过也会检查：

```bash
.venv/bin/pytest -q tests/unit/test_config.py -k redacts
```

## 九、它还不完美

第一个，**整个网页共用一个引擎**。所有的标签页，用的是同一个运行时，所以你在一个标签页里换了模型，或者换了工作目录，其他标签页也会跟着变。自己一个人用还好，想给一个团队用，就得重新设计了。

第二个，**网页不能审批**。第 3 章提过，网页启动时是拦截模式，设置里也只能换成全部放行，没有“问一问”这一档。现在你能看出，缺的是什么了：网页在请运行时跑对话的时候，没有交给它审批处理器；翻译事件的时候，也没有专门处理“需要审批”。补上这两处，再做一个弹窗，就差不多了。

第三个，**锁认的是聊天窗口，不是会话**。平时一个窗口对着一个会话，没有区别。可如果你开了两个窗口，用 `/resume` 回到了同一个会话，这就是两把锁、一份状态。我试过，两边同时说话，其中一边的话就丢了。运行时自己也没有防这件事。更稳妥的做法，是把锁挪到运行时里，按会话编号来锁。

## 十、回头看这一章

这一章讲的是界面，却几乎没有讲界面长什么样。因为真正重要的，是界面和引擎之间的那条线。

引擎往外说的，是**事件**。界面往里说的，是**命令**。只要这两样东西是稳定的，线的两边就可以各自变化。终端再怎么改，影响不到引擎；框架再怎么升级，影响不到界面。

到这里，第 0 章列下的九个需求，全都实现了。Luban 已经是一个完整的产品。

但是，一个开源项目，做完的那一天，才是真正开始的那一天。会有人提需求，会有人报问题，也会有人像你一样，想为它写一点东西。

所以剩下的两章，轮到自己动手了。下一章，先从最小的开始：把做好的东西拆开看看，再亲手装一个零件上去。
