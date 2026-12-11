# 第 8 章　给它找几个同事

## 一、自己看自己，总觉得没问题

你写完一篇文章，自己检查了三遍，觉得没问题了。发给同事，他一眼就看出第一段有个错别字。

不是你不认真，而是你脑子里已经有了正确的版本，看的时候，眼睛会自动把错的补成对的。

Luban 也一样。让它写完代码再自己检查，它会说：我检查过了，一切正常。因为它的上下文里，装满了自己当初为什么这么写的理由，它看什么都合理。

还有另一种情况。你让它调研一个问题，它翻了三十个文件，搜了十个网页，最后得出一句结论。结论只有一句，但那三十个文件的内容，全都留在了它的上下文里，占着地方，干扰着后面的工作。

这两种情况，根子上是同一个问题：**所有事情都挤在一个脑子里。**

解决的办法，就是给它找几个同事。

## 二、把需求拆开

“找同事”，说的其实就是子代理：主代理把一件事派给另一个代理，等它做完，只拿回结果。这里有四个问题。

第一，**需要哪几种同事？** 不能随便找，每一个都要有存在的理由。

第二，**告诉他多少？** 是把前面的对话全告诉他，还是只说这次要做什么？

第三，**给他多大的权力？** 负责调研的人，需要能改代码吗？

第四，**他会不会绕开规矩？** 第 3 章定了规矩，危险的命令要审批。如果主代理自己不执行，而是派一个子代理去执行，这个规矩还管用吗？

验收标准是：评审的人，不知道主代理当初是怎么想的；只读的角色，真的改不了任何东西；派出去的人，受同样的安全约束；子代理出了问题，不能把主代理拖垮。

## 三、最重要的选择：告诉他多少

四个问题里，最关键的是第二个。DeepAgents 给了两种方式。

一种叫**隔离**。新来的同事对之前的事一无所知，你写一张便条交给他，上面写清楚要做什么。他做完，也只还给你一张便条。

另一种叫**分叉**。相当于把自己复制一份，前面聊过的它全知道，然后去做一件具体的事。

```mermaid
flowchart TD
    M["主代理<br/>一大堆对话历史"]
    M -- 一张便条 --> A["隔离：一无所知<br/>干净、客观"]
    M -- 全部历史 --> B["分叉：什么都知道<br/>不用交代背景"]
    A -- 一张便条 --> M
    B -- 一张便条 --> M
```

分叉听起来更方便，不用解释背景，还能利用缓存，因为前面的内容和主代理一模一样。

但回想一下我们为什么要找同事。评审，要的就是**不知道**，知道得越多，越容易被带偏。调研，要的就是**干净**，不把杂乱的过程带回来。两个场景，要的恰恰都是隔离。

所以 Luban 的默认选择是隔离。分叉也准备好了，但默认不开启。

这里有一个反直觉的道理：我们平时总想给模型更多的信息，但有时候，**少知道一点，反而做得更好。**

## 四、挑选同事

选定了隔离，来看需要哪几种角色。

第一位，**评审员**。专门检查代码，只能看，不能改。

第二位，**调研员**。专门查资料，也是只能看，不能改。

第三位，**通用助手**。什么都能干，用来处理那些过程很繁琐、但主代理只关心结果的任务。

这最后一位，DeepAgents 本来就自带了。那为什么还要重新定义一遍？因为自带的那位，**不知道我们的规矩**。他不知道 Luban 的审批模式，不知道哪些技能被禁用了，也没有装刹车。如果不管他，他就是规矩上的一个大洞。

## 五、划分模块

这一章的代码很集中，都在一个文件里，它为每个角色写一份说明，包括名字、职责、能用的工具、该装的中间件。装配工厂拿着这些说明，交给框架。

```mermaid
flowchart TD
    F["装配工厂"] --> S["子代理模块<br/>写好每个角色的说明"]
    S --> G["通用助手<br/>能读写、受审批约束"]
    S --> R["调研员<br/>只读"]
    S --> V["评审员<br/>只读 + 查看 Git 改动"]
```

```text
luban/
├── agent/subagents.py             子代理模块
└── tools/git_readonly_tool.py     只读的 Git 工具
```

主代理手里则多了一个工具，叫任务，用来派活：派给谁，做什么。

## 六、详细设计：要写哪些类和函数

| 验收标准 | 由谁负责 | 输入 → 输出 |
|---|---|---|
| 评审员不知道前因后果 | `build_default_subagents()`，设为隔离 | 零件 → 角色列表 |
| 只读角色改不了东西 | `_build_read_only_fs_middleware()` | 后端 → 只读的文件中间件 |
| 能看 Git 又不能乱跑命令 | `create_git_inspect_tool()` | 项目目录 → 一个工具 |
| 通用助手守同样的规矩 | `build_general_purpose_subagent()` | 审批策略等 → 一份角色说明 |
| 出问题不拖垮主代理 | 循环护栏的软刹车 | 见第 7 章 |

你会发现，这一章**几乎没有新的类**，全是函数。为什么？

因为角色本身没有行为，它只是一份说明：叫什么，会什么，用什么工具，装哪些中间件。真正让它跑起来的是框架。说明就是数据，用一个字典就够了，不需要为每个角色写一个类。

**不是所有东西都要写成类。** 有状态、有行为的，才值得；只是一份数据，就让它是数据。

```mermaid
classDiagram
    class SubAgent {
        框架定义的角色说明
        name
        description
        system_prompt
        tools
        model
        middleware
        mode
        interrupt_on
    }
    class build_default_subagents {
        函数
        返回 researcher 和 reviewer
    }
    class build_general_purpose_subagent {
        函数
        返回 general-purpose
    }
    class _BackendAwareFilesystemMiddleware {
        +name
        +bind_backend(backend)
    }
    build_default_subagents ..> SubAgent : 生成
    build_general_purpose_subagent ..> SubAgent : 生成
    build_default_subagents ..> _BackendAwareFilesystemMiddleware : 后端未知时用
```

### 函数一：build_default_subagents

```python
# luban/agent/subagents.py
def build_default_subagents(
    ctx: ToolContext, *, model: BaseChatModel, backend: BackendProtocol | None = None,
    approval_policy: ApprovalPolicy | None = None, enable_fork_worker: bool = False,
    workspace_dir: Path | None = None, max_consecutive_tool_failures: int = 3, ...
) -> list[SubAgent]: ...
```

1. 调研员的工具，从登记簿里按名单挑，不在名单里的一律不给。
2. 评审员的工具，只有看 Git 的那一个。
3. 两者都用只读的文件中间件，都隔离，都用软刹车。
4. 分叉的那个，默认不加；要加，必须带上审批的规矩。

### 函数二：build_general_purpose_subagent

1. 名字必须和框架自带的一样，才能顶替它。
2. 主代理只读，它也只读。
3. 主代理是拦截，它也装拦截；主代理是询问，它也要询问。
4. 用**同一个**审批策略对象，不能新建一个。
5. 主代理有备用模型，它也要有。
6. 禁用的技能，它也不能用。

这六条，其实就是一句话：**主代理有的约束，它一条都不能少。** 把完整的函数拿出来，对着看一遍：

```python
# luban/agent/subagents.py，build_general_purpose_subagent（函数主体）
gp_middleware: list[AgentMiddleware] = [
    LubanSkillsMiddleware(
        backend=backend, sources=list(skill_sources), disabled_skills=list(disabled_skills),   # ⑥
    ),
    LoopGuardMiddleware(max_consecutive_failures=max_consecutive_tool_failures, raise_on_trip=False),
]
if read_only_backend:                                                    # ②
    gp_middleware.append(_build_read_only_fs_middleware(backend))
if approval_policy.approval_mode == "deny_dangerous":                    # ③
    gp_middleware.append(CommandDenyMiddleware(approval_policy))         # ④
if fallback_models:                                                      # ⑤
    gp_middleware.append(ModelFallbackMiddleware(fallback_models[0], *fallback_models[1:]))

spec: SubAgent = {
    "name": GENERAL_PURPOSE_SUBAGENT["name"],                            # ①
    "description": GENERAL_PURPOSE_SUBAGENT["description"],
    "system_prompt": GENERAL_PURPOSE_SUBAGENT["system_prompt"],
    "model": model,
    "skills": list(skill_sources),
    "middleware": gp_middleware,
    "mode": "isolated",
}
if (interrupt_on := approval_policy.to_interrupt_on()) is not None:      # ③
    spec["interrupt_on"] = interrupt_on
return spec
```

再看一个细节，名字和提示词都是从框架的常量里取的，而不是自己抄一遍。万一框架哪天改了名字，这里会自动跟着变，不会因为名字对不上，让自带的那个又溜回来。

### 函数三：create_git_inspect_tool

1. 只接受四个固定的选项，其他的返回提示，列出可选项。
2. 不接受任何自由输入的参数。
3. 在指定的项目目录里执行。
4. 输出太长要截断，别把子代理的上下文撑爆。
5. 目录不是 Git 仓库，要说清楚，不能崩溃。

## 七、逐个角色，从设计到实现

### 先弄清楚：派一次活，到底传了什么

在设计角色之前，先要知道框架派活的时候，到底做了什么。不弄清楚这个，后面很多现象都解释不了。

主代理手里有一大堆状态：完整的对话、待办清单、已加载的技能、冻结的提示词，还有 Luban 自己加的各种计数。派活的时候，哪些会交给子代理？

隔离模式下，**对话不给**，换成只有一条消息，就是那张便条。待办清单、技能目录，也不给，子代理有自己的。还有一类，叫**私有状态**，是中间件给自己留的小抄，别人不该看见，也不给。

```mermaid
flowchart LR
    subgraph M["主代理的状态"]
        A["对话"]
        B["待办、技能目录"]
        C["私有状态<br/>冻结的规矩和记忆、各种计数"]
    end
    A -- 换成一张便条 --> S["子代理"]
    B -- 不给 --x S
    C -- 不给 --x S
```

做完以后，子代理也只交回**最后一句话**。它中间读过的文件、走过的弯路，全都留在它那边，随着它一起消失。

记住这张图，有两件事就好理解了。

第一，**子代理为什么省上下文**：因为几十个文件进去，只有一句话出来。

第二，**子代理为什么不懂项目的规矩**：因为冻结的规矩和记忆，恰好就属于私有状态。这个问题，后面“还不完美”里还会再讲。

### 派给谁，模型怎么知道

还有一个问题。主代理手里有三个同事可以选，它怎么知道该派给谁？

答案是看介绍。每个角色都有一段简介，会出现在派活工具的说明里，模型就靠这段话来挑人。所以这段简介，不是写给人看的注释，而是**写给模型看的招聘启事**。

看看调研员的：

```python
# luban/agent/subagents.py，researcher 的 description（节选）
"Isolated read-only researcher for broad, independent multi-source research "
"(archived session history or public web docs). "
"Do NOT use for routine local code reading, single-repo debugging, ..."
```

前半句说他擅长什么，后半句说**什么时候不要找他**。后半句往往更重要。

如果只写前半句，“擅长调研”，模型就会觉得，读一个文件也算调研吧，于是事事都派出去。而派一次活，就要开一个全新的环境，从头了解情况，比自己动手慢得多，也贵得多。

所以写简介的时候，别忘了写清楚边界。**不说“不要”，它就会以为都“可以”。**

### 评审员：看得到，碰不着

设计评审员，从他需要什么开始想。

他要看代码，所以要有读文件、搜索的能力。他要看改了什么，所以要能看 Git 的改动。他不该改任何东西，所以不能有写文件和执行命令的能力。

怎么保证他改不了？可以在提示词里写：请不要修改文件。但这只是请求，模型有可能不听。第 2 章我们学过一个办法：**不给他工具**。

```python
# luban/agent/subagents.py，build_default_subagents（节选）
reviewer: SubAgent = {
    "name": "reviewer",
    "system_prompt": _REVIEWER_SYSTEM_PROMPT,
    "tools": reviewer_tools,
    "model": model,
    "middleware": [
        _build_read_only_fs_middleware(backend),
        LoopGuardMiddleware(max_consecutive_failures=..., raise_on_trip=False),
    ],
    "mode": "isolated",
}
```

看中间件这两行。第一个是只读的文件系统，它和框架自带的重名，于是把自带的那个替换掉了，里面只有列目录、读文件、查找、搜索，没有写，也没有执行命令。第二个是上一章的护栏，用的是软刹车，他要是卡住了，会收到警告，但不会把主代理一起拖垮。最后一行，隔离模式。

### 一个专门为他做的工具

问题来了，没有执行命令的能力，他怎么看 Git 的改动呢？

给他执行命令，再限制只能执行 Git 命令行不行？太危险了，Git 能做的破坏也不少，而且限制总有漏洞。

更好的办法，是专门做一个只能看的工具。而且不让他传命令，只让他**从几个选项里选**：

```python
# luban/tools/git_readonly_tool.py（简化）
_GIT_COMMANDS = {
    "status": ("git", "status", "--short"),
    "diff": ("git", "diff"),
    "staged_diff": ("git", "diff", "--cached"),
    "log": ("git", "log", "-n", "10", "--oneline"),
}
```

只有四个选项，每个对应一条写死的命令，选别的就报错。他没有任何机会输入自己的内容，也就没有任何空子可钻。

这是设计工具的一个好习惯：**能用选项的地方，就不要用输入框。**

### 评审员的岗位说明

再看看提示词，它规定了评审员该怎么工作。里面有几句很值得学：

```python
# luban/agent/subagents.py，_REVIEWER_SYSTEM_PROMPT（节选）
"You did not produce this work and MUST NOT defend the main agent's decisions.\n\n"
...
"3. Cite concrete `file:line` evidence for every claim and finding.\n"
...
"- **Verdict:** `PASS` | `REVISE` | `UNCERTAIN`\n"
```

第一句，**这不是你写的，不要替它辩护**。从身份上就切断了他护短的念头。

第二句，**每个结论都要指出具体的文件和行号**。没有证据，就不许下结论，这样能减少凭空编造。

第三句，**结论只有三种：通过，要改，拿不准**。特意给了“拿不准”这个选项，因为如果只有通过和不通过，他拿不准的时候就只能硬猜。

### 只给工具还不够，地图也要接对

评审员的只读文件系统，有个地方很容易忽略：它用的地图，必须和主代理是同一张。

第 2 章说过，文件系统中间件需要一张假地图，才知道“斜杠”指的是哪里。我们给评审员换了一个只读的中间件，如果忘了把地图交给它，它就会用默认的那一张。那张地图上，可没有你的项目。评审员打开一看，空空如也，于是很认真地告诉你：没有发现任何问题。

这种错误最可怕，因为它**不报错**。它看起来工作得很好，只是什么都没看到。

所以创建的时候，一定要把地图传进去：

```python
# luban/agent/subagents.py，_build_read_only_fs_middleware（节选）
if backend is not None:
    return FilesystemMiddleware(backend=backend, tools=list(_READ_ONLY_FILESYSTEM_TOOLS))
return _BackendAwareFilesystemMiddleware(tools=list(_READ_ONLY_FILESYSTEM_TOOLS))
```

那最后一行是干什么的？是为了应对另一种情况：创建的时候，地图还没画好。这时就先造一个“会等地图”的版本，等框架组装到它，把地图递过来，它再把自己重新装一遍。

同样，查看 Git 改动的工具，也要告诉它工作目录在哪里，否则它会在 Luban 启动的那个目录里看改动，而不一定是你的项目。

### 调研员：同样的骨架

调研员和评审员几乎一样，也是只读，也是隔离，也有软刹车。区别在于工具：他不需要看 Git，但需要搜历史、抓网页。

给工具的方式也值得一看：从登记簿里拿到所有工具，再按一份名单**挑选**：

```python
# luban/agent/subagents.py（节选）
_RESEARCHER_DOMAIN_TOOLS = frozenset({"session_search", "web_fetch"})
...
researcher_tools = [tool for tool in available_tools if tool.name in _RESEARCHER_DOMAIN_TOOLS]
```

用的是“只允许这些”，而不是“不允许那些”。这样以后登记簿里加了新工具，默认是不给他的，除非你明确写进名单。**白名单，永远比黑名单更让人放心。**

### 通用助手：把规矩带给他

最后是通用助手。他什么都能干，所以最危险。重新定义他，就是为了把主代理的规矩，一条条带过去：

```python
# luban/agent/subagents.py，build_general_purpose_subagent（节选）
if read_only_backend:
    gp_middleware.append(_build_read_only_fs_middleware(backend))
if approval_policy.approval_mode == "deny_dangerous":
    gp_middleware.append(CommandDenyMiddleware(approval_policy))
...
if (interrupt_on := approval_policy.to_interrupt_on()) is not None:
    spec["interrupt_on"] = interrupt_on
```

主代理是只读的，他也只读。主代理是拦截模式，他也装上拦截。主代理是询问模式，他也要询问。用的是**同一个审批策略对象**，所以用户允许过的命令，对他同样有效。

这里要记住一条重要的经验：**子代理不会自动继承主代理的规矩。** 你给主代理加了一条新的约束，一定要想想，子代理这边，是不是也要加上。

### 为什么不干脆继承主代理的全部中间件

看到这里，你可能会想：一条一条地带规矩，太容易漏了。为什么不把主代理的中间件整个复制一份给他？

我们来推演一下，如果真这么做，会发生什么。

归档中间件跟过去了，子代理的每一句自言自语，都会被存进你的聊天记录。学习提醒跟过去了，子代理干着活，忽然被提醒该记点东西，于是把一次临时任务里的细节，写进了你的长期记忆。硬刹车也跟过去了，子代理失败三次，整个任务就炸掉了。

全继承，会把不该有的也带过去。全不继承，又会把该有的漏掉。所以只能**挑**。

挑的标准其实很清楚：**管安全的，必须带；管记忆的，不要带；管稳定的，换成温和的版本再带。**

按这个标准对照一遍：审批和拦截，带了；归档、记忆、学习提醒，没带；循环护栏，换成了软刹车。每一条都对得上。

那么项目规矩呢？它既不管安全，也不算记忆，是“干活需要知道的背景”。按理说，通用助手和评审员都应该带上。现在没带，所以它成了这一章最大的一个缺口。

## 八、跟着一次评审走一遍

用户写完了代码，输入斜杠评审。

```mermaid
sequenceDiagram
    actor U as 用户
    participant M as 主代理
    participant V as 评审员
    U->>M: 斜杠 review
    Note over M: 命令变成一段提示词
    M->>V: 便条：请评审当前的改动
    Note over V: 全新的上下文，一无所知
    V->>V: 看 Git 改动
    V->>V: 读相关文件
    V-->>M: 便条：需要修改，第 42 行有问题
    M-->>U: 转达评审结果
```

这条命令其实什么都没做，只是变成了一段提示词，让主代理去派活。主代理调用任务工具，指名评审员，写一张便条。

评审员在一个全新的环境里醒来。他不知道用户说过什么，也不知道主代理为什么这么写，手里只有这张便条。他看了改动，读了文件，写下结论和证据。

主代理拿到这张便条，转达给用户。评审员看过的那些文件，读过的那些代码，都随着他一起消失了，没有占用主代理的任何空间。

以后想改东西：想加一个新角色，去子代理模块，照着评审员写一份；想改评审的标准，去改他的岗位说明；想给调研员更多工具，去改那份名单。

## 九、怎么证明它是对的

最要紧的是第四个问题，子代理会不会绕开规矩。有一个测试，专门模拟了这种“借刀杀人”：主代理自己不删，派通用助手去删。

```python
# tests/integration/test_agent_e2e.py（节选）
# test_e2e_general_purpose_subagent_enforces_deny_dangerous
assert tmpdir.exists()
gp_second_call = fake_llm.recorded_calls[2]
gp_tool_msgs = [m for m in gp_second_call if isinstance(m, ToolMessage)]
assert "denied" in str(gp_tool_msgs[0].content).lower()
```

目录还在，说明没删成。再看子代理收到的消息，里面写着拒绝，说明它确实是被规矩拦下的，而不是碰巧没执行。

```bash
.venv/bin/pytest -q tests/integration/test_agent_e2e.py -k general_purpose_subagent
```

## 十、它还不完美

第一个，也是影响最大的一个：**子代理不知道项目的规矩**。第 5 章我们花了大力气，让主代理读取项目规矩和记忆，但这两个中间件没有装给子代理。我看过他们收到的内容，确实没有。所以评审员在评审的时候，并不知道你的项目规定了“必须用 pytest”。“不知道主代理的想法”是故意的，“不知道项目的规矩”却是遗漏。

第二个，**新文件容易被漏看**。看改动的那个选项，不包括还没有加入 Git 的新文件。评审员得先从状态列表里发现它，再自己去读，如果他偷懒，就会漏掉。

第三个，**子代理用的是和主代理一样的模型**。调研这种活，用便宜一些、快一些的模型也许就够了，但现在还不能单独设置。

## 十一、回头看这一章

这一章，我们给 Luban 找了三个同事。回想一下，每个人的设计，其实都是在回答三个问题：**该知道什么，能做什么，守什么规矩。**

评审员，什么都不知道，只能看，所以客观。调研员，只带着问题去，只带着答案回来，所以干净。通用助手，什么都能做，所以要把所有规矩都带上。

到这里，Luban 里面的功夫已经做得差不多了。它能聊，能干，守规矩，有记性，会学习，跑得稳，还会分工。

但是，它现在还只是一个引擎。普通用户要的，是一辆能开的车。下一章，我们给引擎装上方向盘。
