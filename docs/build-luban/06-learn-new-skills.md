# 第 6 章　教它新本事

## 一、同样的话，说了十遍

你们团队发布新版本，有一套固定的流程：先跑一遍测试，再更新版本号，然后写更新日志，最后打标签。

每次发布，你都得把这套流程给 Luban 从头讲一遍。讲到第十遍，你忍不住想：能不能教它一次，以后说一声“发布”，它就全明白了？

你可能会说，这不就是记忆吗，上一章刚做过。

试试看。把这套流程写进记忆里，会发现两个问题。第一，写不下，记忆总共就两千多个字符，一套流程就占满了。第二，不划算，记忆每次请求都要带上，可你一个月才发布一次，剩下的时间，它都白白占着地方。

记忆适合记一句话的事实，比如“用 pytest”。而流程是一整套做法，又长，又不常用。**它需要的不是记忆，是技能。**

## 二、把需求拆开

这一章要解决的，是怎么让 Luban 的本事能够不断增加，而又不用改代码。有四个问题。

第一，**技能长什么样？** 最好人能直接写，模型也能直接读。

第二，**技能多了怎么办？** 装了五十个技能，总不能把五十篇说明全发给模型。

第三，**怎么马上用上？** 刚装好一个技能，现在就想用，难道要重开一个会话？这里又撞上了第 5 章的老问题：不能动系统提示词。

第四，**有些本事不是靠说明就能学会的，怎么办？** 比如查询公司的数据库，光有说明没有用，得真的有一个能查的工具。

验收标准是：不改代码就能加技能；装再多技能，也不会把提示词撑大多少；新建的技能当场就能用，而且不破坏缓存。

## 三、像查字典一样

先想第二个问题，技能多了怎么办。想想你是怎么用一本厚厚的菜谱的。

你不会把整本书背下来。你先翻**目录**，找到想做的那道菜，再翻到那一页，照着**正文**做。如果正文说“酱料的做法见附录”，你才会去看**附录**。

技能也可以这样分成三层：

```mermaid
flowchart LR
    A["目录<br/>名字 + 一句话简介<br/>一直在提示词里"] -- 用得上 --> B["正文<br/>SKILL.md 全文<br/>需要时才读"] -- 正文提到 --> C["附录<br/>脚本、模板、参考资料<br/>用到时才读"]
```

系统提示词里，只放目录，每个技能就一两行。模型觉得某个技能用得上，就自己去读正文。正文里提到附录，再去读附录。

这个办法叫**渐进披露**。装五十个技能，提示词里也只多了五十行目录，而正文可以写得很详细，因为不用的时候，它一个字都不占。

技能长什么样，也就顺理成章了：一个技能就是一个文件夹，里面有一个说明文件，开头写名字和简介，后面写正文；附录放在旁边的子文件夹里。

```text
release-checklist/
├── SKILL.md        开头是名字和简介，后面是正文
├── scripts/        附录：脚本
├── references/     附录：参考资料
├── templates/      附录：模板
└── assets/         附录：其他素材
```

都是普通的文本文件，人能写，模型能读，还能放进代码仓库里分享给同事。

DeepAgents 已经自带了这套机制。所以我们真正要动脑筋的，是第三个问题。

## 四、刚教会的，怎么马上用

设想这样一个场景。你和 Luban 正聊着，忽然想起同事写过一个发布流程的技能，于是开了另一个窗口，用一条命令把它装了进来。回到刚才的会话，你说：就用那个技能，发布一次吧。

它一脸茫然。因为技能的目录在会话开始的时候就冻结了，里面没有这个新技能。

更新目录不就行了？不行。目录在系统提示词里，一改，缓存就全没了。第 5 章花了那么大的力气保住的东西，不能就这么丢了。

那怎么办？回想一下第 5 章的那句话：对话管当下。

新技能现在就要用，那就不要动目录，而是把它的正文，当作一条消息，直接放进对话里。消息加在最末尾，前面的内容都没变，缓存完好无损。等到下一个新会话，目录自然会重新生成，到时候它就名正言顺地出现在里面了。

什么时候放进去？由用户来点名。你输入斜杠，加上技能的名字，就是在说：这一轮，请务必用这个技能。

这里有一条很有意思的规律，请记住它：**凡是想在会话中途告诉模型的新东西，都往消息里放，不要动系统提示词。** 第 5 章的学习提醒是这样，这里的技能也是这样。以后你自己加功能，大概率也会用到。

## 五、划分模块

还是三个问题。

谁会用到技能的读写？模型要用，它会自己创建技能；命令行要用，列出技能、安装技能；网页也要用，可以在界面上编辑。所以有一个独立的**技能管理器**，放在领域层。

谁来触发？冻结目录、点名注入，每次都得自动处理，是中间件，叫**技能中间件**。创建技能，由模型决定，是工具。

另外还有一个**安装器**，负责从网上的代码仓库，把一整包技能装进来。

至于第四个问题，真正的外部工具，走的是另一条路，叫 **MCP**，等下单独讲。

```mermaid
flowchart TD
    F["装配工厂"] --> M["技能中间件<br/>冻结目录、点名注入"]
    F --> T["技能工具<br/>模型自己创建技能"]
    T --> S["技能管理器<br/>校验、读写"]
    U["命令行、网页"] --> S
    I["安装器<br/>从仓库安装"] --> S
    S --> D[("技能目录")]
    M -- 读 --> D
    X["MCP 加载器<br/>接入外部工具"] --> F
```

```text
luban/
├── skills/manager.py            技能管理器
├── skills/installer.py          安装器
├── skills/defaults/             自带的技能
├── middleware/skills.py         技能中间件
├── tools/skill_manage_tool.py   技能工具
└── tools/mcp_loader.py          MCP 加载器
```

## 六、详细设计：要写哪些类和函数

| 验收标准 | 由谁负责 | 输入 → 输出 |
|---|---|---|
| 不改代码就能加技能 | `SkillManager.create()` | 名字、内容 → `SkillResult` |
| 改坏了要拦住 | `SkillManager.patch()` 与 `_validate_frontmatter()` | 旧文、新文 → `SkillResult` |
| 写不到目录外面 | `_resolve_skill_dir()`、`_resolve_confined_file()` | 名字、路径 → 真实路径，或错误 |
| 提示词不被撑大 | `LubanSkillsMiddleware.before_agent()` | 会话状态 → 冻结的目录 |
| 新技能当场可用 | `LubanSkillsMiddleware.before_model()` | 点名名单 → 一条消息 |
| 能装别人的技能 | `install_skills_from_source()` | 地址 → 安装报告 |
| 能接外部工具 | `open_mcp_tools()` | 配置 → 工具列表 |

```mermaid
classDiagram
    class SkillManager {
        -_skills_dir
        -_guard_agent_created
        +create(name, content) SkillResult
        +edit(name, content) SkillResult
        +patch(name, old_text, new_text) SkillResult
        +delete(name) SkillResult
        +write_file(name, rel_path, content) SkillResult
        +list_skills()
        +read_skill(name)
        -_resolve_skill_dir(name)
        -_resolve_confined_file(skill_dir, rel_path)
        -_scan_if_guarded(content)
    }
    class SkillResult {
        +success
        +path
        +message
        +error
    }
    class SkillsMiddleware {
        框架自带
    }
    class LubanSkillsMiddleware {
        -_disabled_skills
        +name
        +before_agent(state)
        +before_model(state)
        -_prepare_pin_targets(names, metadata)
        -_resolve_pin_responses(...)
    }
    class install_skills_from_source {
        函数
    }
    class SkillInstallReport {
        +installed
        +updated
        +skipped
        +failed
    }
    SkillManager ..> SkillResult
    SkillsMiddleware <|-- LubanSkillsMiddleware
    install_skills_from_source ..> SkillManager : 调用它来新建
    install_skills_from_source ..> SkillInstallReport : 返回
```

请留意结果类，`SkillResult`，和第 5 章的记忆结果类，长得几乎一样。这不是巧合。凡是要给模型看结果的操作，Luban 都是同一种设计：不抛异常，返回一个结果，里面写明成没成、为什么。学会一个，其他的都认得。

### 类一：SkillManager 的实现要求

1. 所有方法，第一步都是解析目录，不合法立刻返回失败。
2. `create`：已存在就拒绝；`edit` 和 `patch`：不存在就拒绝。绝不含糊地“没有就新建”。
3. 说明文件必须有合格的开头，名字要和文件夹一致，简介不能空。
4. 附带的文件，只能放在规定的四个子文件夹里。
5. 写入前要扫描，写入要原子。
6. 写失败了，`create` 要清理干净，`edit` 要恢复原样。

### 类二：LubanSkillsMiddleware 的实现要求

1. 名字必须和框架自带的一样，才能替换它。
2. 冻结目录的逻辑，全部交给父类，自己只做一件事：去掉被禁用的。
3. 点名，能找到目录里的，也能找到刚建的。
4. 点名只生效一次，用完清空。
5. 整个过程，不得改动系统提示词和已冻结的目录。

### 函数：open_mcp_tools

```python
# luban/tools/mcp_loader.py
@asynccontextmanager
async def open_mcp_tools(config: LubanConfig, *, loader_cls=MCPLoader) -> AsyncIterator[list[BaseTool]]: ...
```

1. 配了服务，并且开了工具组，才去连接。
2. 没配，就给一个空列表，调用的人不用写判断。
3. 加载器可以替换，测试时换成假的，不用真的连外面。

第三条就是那个默认参数的用处。这种写法叫**依赖注入**：把要用的东西从参数里传进来，而不是在里面写死。平时用真的，测试时用假的，函数本身一行都不用改。

## 七、逐个模块，从设计到实现

### 技能管理器：让模型写文件，要防着点

技能管理器的接口，和第 5 章的记忆存储很像：新建、修改、局部替换、删除，失败了不抛异常，返回一个结果。这里就不重复了。

我们来看不一样的地方。记忆只有两个固定的文件，而技能是由模型来决定文件名和内容的。这就多了两层风险。

第一层，在名字上。如果模型把技能的名字起成“两个点，斜杠，某某”，就可能跳出技能目录，写到别的地方去。所以名字要有严格的规定：

```python
# luban/skills/manager.py，_resolve_skill_dir（节选）
if not isinstance(name, str) or not SKILL_NAME_RE.match(name):
    return None, f"Invalid skill name {name!r}: must match {SKILL_NAME_RE.pattern}."
skill_dir = self._skills_dir / name
if skill_dir.is_symlink():
    return None, f"Skill directory {name!r} cannot be a symlink."
resolved = skill_dir.resolve()
if resolved == skills_root or not resolved.is_relative_to(skills_root):
    return None, f"Skill path for {name!r} escapes skills directory."
```

一共三道检查。名字只能用小写字母、数字和短横线；不能是软链接，因为软链接可能指向别处；最后再算出真实的位置，确认它确实在技能目录里面。

名字都只剩字母数字了，后面两道不是多余吗？这叫**纵深防御**。每道检查都假设前面的可能会失守。安全的事，宁可啰嗦一点。

第二层风险，在内容上。技能的正文会直接指挥模型做事，万一混进了恶意的指令呢？所以写入之前，同样要过一遍威胁扫描器，也就是第 5 章的那一个。

把这些检查连起来，新建一个技能，`create` 就是这样一条流水线：

```python
# luban/skills/manager.py，SkillManager.create（节选）
skill_dir, dir_err = self._resolve_skill_dir(name)            # ①
if dir_err is not None or skill_dir is None:
    return self._fail(name, dir_err or "Invalid skill directory.")
if skill_dir.exists():                                        # ②
    return self._fail(name, f"Skill {name!r} already exists; ...", path=skill_dir)
_, fm_err = _validate_frontmatter(name, content)              # ③
if fm_err is not None:
    return self._fail(name, fm_err)
if (threat := self._scan_if_guarded(content)) is not None:    # ⑤
    return self._fail(name, f"Skill {name!r} blocked by security guard: {threat}")
try:
    _write_atomic(skill_dir / "SKILL.md", content)
except OSError as exc:
    shutil.rmtree(skill_dir, ignore_errors=True)              # ⑥
    return self._fail(name, f"Failed to create skill {name!r}: {exc}")
```

你会发现，真正干活的只有一行，就是写文件。其余的全是检查。检查都放在前面，越便宜的越靠前：先看名字，再看有没有，再看格式，最后才扫描全文。前面不通过，后面就不用做了。

### 改一个技能，怎么才不会改坏

新建之外，更常用的是修改。流程变了，技能也得跟着改。这里有两种改法，各有各的用处。

一种是整篇重写。简单，但每次都要模型把全文再写一遍，又慢又费钱，还可能不小心漏掉几句。

另一种是局部替换：告诉它旧的那一句是什么，新的是什么。省事，但有一个危险：万一旧的那句话，在文中出现了两次呢？改第一处？全都改？都可能是错的。

Luban 的选择是，不猜。找不到，报错；找到不止一处，也报错，让模型多给一点上下文：

```python
# luban/skills/manager.py，SkillManager.patch（节选）
occurrences = current.count(old_text)
if occurrences == 0:
    return self._fail(name, f"Text {old_text!r} not found in {rel_path!r}.", path=target)
if occurrences > 1:
    return self._fail(name, f"Multiple ({occurrences}) matches for ...", path=target)
```

替换完了，还没有结束。如果改的正好是开头的名字和简介，可能会把格式改坏。一旦改坏，下次启动时，这个技能就会从目录里消失，而且没有人知道为什么。所以替换之后，要重新检查一遍格式，通不过就不保存。

最后是写盘。写到一半断电了怎么办？文件就只剩半截。所以先写到一个临时文件里，写完整了，再一下子换过去。要么是旧的，要么是新的，不会有半截的。这叫**原子写入**，第 5 章写记忆的时候，用的也是它。

### 附录文件，只许放在四个抽屉里

技能除了正文，还可以带附录：脚本、模板、参考资料、素材。这些文件的路径也是模型给的，比技能的名字更难防，因为它允许有斜杠。

所以限制更严。附录只能放在四个目录里：`scripts`、`templates`、`references`、`assets`，别处一概不许。路径里不许有“两个点”，不许是绝对路径。而且要一级一级地查，路上任何一级是软链接，都不放行：

```python
# luban/skills/manager.py，_resolve_confined_file（节选）
cursor = skill_dir
for part in parts:
    cursor = cursor / part
    if cursor.is_symlink():
        return None, f"Symlink traversal is not allowed: {rel_path!r}."
```

正文那个文件呢？想用写附录的办法去改它，也不行，会被告知请用修改正文的方法。因为正文要查格式，走这条路就绕过去了。

### 技能中间件：替换，而不是添加

目录的冻结和渐进披露，框架自带的技能中间件已经做了。Luban 只差两样：能禁用某个技能；点名的时候，能找到刚刚新建的。

已经有一个现成的，只想改一点点，怎么办？再加一个自己的中间件，就会有两个技能中间件同时工作，目录会出现两遍。

第 1 章说过，同名的中间件会被替换。所以 Luban 的办法是：继承它，再取一个一模一样的名字：

```python
# luban/middleware/skills.py，LubanSkillsMiddleware（简化）
class LubanSkillsMiddleware(SkillsMiddleware):
    @property
    def name(self) -> str:
        return "SkillsMiddleware"
```

这样既留住了父类的全部本事，又能改掉想改的那一点，框架的代码一行都不用动。

冻结目录的时候也一样，父类已经做对的，就不再写一遍，只在最后去掉被禁用的：

```python
# luban/middleware/skills.py，before_agent（节选）
result = super().before_agent(state, runtime, config or {})
return self._filter_disabled(result)
```

### 点名注入：先查目录，再去磁盘找

再看点名。用户输入了斜杠加技能名，这个名字会被放进会话状态。中间件在调用模型之前，发现有人被点了名，就去把它的正文找出来，变成一条消息。

难点在于，去哪里找？冻结的目录里有的，直接就知道路径。目录里没有的，可能是刚建的，就到各个技能目录里挨个去找：

```python
# luban/middleware/skills.py，_prepare_pin_targets（节选）
if name in by_name:
    skill = by_name[name]
    known[name] = skill
    download_paths.append(skill["path"])
else:
    for source_path in reversed(self.sources):
        skill_dir = str(PurePosixPath(to_posix_path(source_path)) / name)
        skill_md = str(PurePosixPath(skill_dir) / "SKILL.md")
        candidates.append((skill_dir, skill_md))
        download_paths.append(skill_md)
```

请看那个倒序。技能可能来自好几个地方：Luban 自带的、你额外配置的、你自己建的。它们按优先级从低到高排着队，所以倒过来找，就是先找你自己建的。万一重名，以你的为准。这样，你觉得自带的某个技能不合用，建一个同名的，就能盖过它。

找到之后，做成一条消息插进对话，再把点名清空，免得下一轮又插一遍。从头到尾，目录和系统提示词都没有动过。

### 点名的时候，顺手做的几件事

点名的代码里，还藏着几个小小的考虑。

最简单的一个：被禁用的技能，点名也不给。既然关了，就要关得彻底，不能从旁边的门再进来。

另外还有三个。

**第一，再查一遍名字。** 名字是用户输入的，要拿它去拼路径。万一有人输入“两个点，斜杠”呢？所以哪怕前面创建的时候查过，这里也要再查一遍。因为这条路上来的名字，没有经过创建那一关。

**第二，一次全取回来。** 一个新技能，要到三个目录里去找；点名两个，就是六个位置。一个个去读，就要读六次。所以先把所有可能的位置列出来，一次读完，再来挑。

**第三，读到了，还要核对。** 读到一个文件，不代表它就是要找的技能。要看看里面写的名字，和点的名字是不是一致：

```python
# luban/middleware/skills.py，_resolve_pin_responses（节选）
for skill_dir, skill_md in missing_candidates.get(name, ()):
    resp = by_path[skill_md]
    meta = _skill_metadata_from_response(resp, skill_dir, skill_md)
    if meta is not None and meta["name"] == name:
        resolved_skills.append(meta)
        resolved_responses.append(resp)
        break
```

最后那个“跳出”很关键。候选的位置是从高优先级到低优先级排好的，找到第一个合格的，就不再往下找了。这样，你自己建的，就盖过了自带的。

### 安装器：别人写的技能，能信吗

技能就是一个文件夹，那么把别人的拿来用，不就是复制一下吗？

真要做，得先想明白一件事：它是陌生人写的。技能的正文会直接指挥模型做事，相当于让一个陌生人给你的助手下命令。所以安装的时候，要层层设防。

来看流程。给它一个地址，可能是本地目录，也可能是网上的代码仓库。如果是网上的，先下载到一个临时目录，而不是直接下载到技能目录里。然后在里面找，哪些文件夹里有说明文件，那就是技能。

接着，一个一个地装。请注意，它并不是自己去复制文件，而是调用技能管理器来新建：

```python
# luban/skills/installer.py，_install_from_directory（节选）
exists = manager.read_skill(name) is not None
if exists and not force:
    report.skipped.append(name)
    continue

res = manager.edit(name, content) if exists else manager.create(name, content)
if not res.success:
    report.failed.append((name, res.error or "Unknown skill validation error"))
    continue
```

这一步很妙。前面给技能管理器做的所有检查，名字、格式、威胁扫描，安装的时候全都自动生效了，一行都不用重写。这就是当初把它独立出来的回报。威胁扫描默认是开的，除非你在安装时明确说信任它，加上 `--no-guard`。

再看这几行的取舍。已经有同名的，默认跳过，不覆盖，因为那可能是你自己改过的。有一个装失败了，记下来，接着装下一个，不会因为一个坏的，连累一整包。

最后，还会记一本账：这一包里有哪些技能，从哪里来的。以后想整包卸载，照着账本删就行。记账的时候，只记这次真正装上的，跳过的不记。因为跳过的那个，可能是你自己写的，记进去，卸载时就跟着没了。如果只卸载其中一个，账本里也会跟着划掉它；划到一个不剩，这一包的记录也就没了。

### MCP：接上外面的工具

再来说说外部工具。技能再厉害，也只是一份说明书，教的是怎么用现有的工具。想让它去查数据库、发邮件，就得给它新的工具。

总不能每接一个系统，就写一段代码。MCP 就是为此而生的一个统一标准，你可以把它想象成工具界的 USB 接口：别人按照这个标准做好工具，你只要在配置里写上怎么连接，就能直接用。

Luban 启动的时候，读取配置，连接上这些服务，拿到工具，剩下的就和自己的工具一样了：

```python
# luban/tools/mcp_loader.py，open_mcp_tools（节选）
enabled = set(config.toolsets.enabled)
if config.mcp_servers and ("mcp" in enabled or "full" in enabled):
    async with loader_cls(config.mcp_servers) as mcp_loader:
        yield list(await mcp_loader.load_tools())
        return
yield []
```

注意这里有两个条件：既要配置了服务，也要打开 MCP 这个工具组。只配了服务却没打开工具组，是不会生效的，这一点很容易让人困惑。

### 把配置翻译成连接

刚才说，只要在配置里写上怎么连接就能用。那配置是怎么变成连接的？

外部服务有两种。一种装在你自己的电脑上，需要一条启动命令；另一种在网上，需要一个网址。两种要填的东西完全不同。

所以在连接之前，有一步翻译，顺便检查：

```python
# luban/tools/mcp_loader.py，build_mcp_connections（节选）
if cfg.transport == "stdio":
    if not cfg.command:
        raise ValueError(f"MCP server {name!r} with stdio transport requires 'command'.")
    ...
elif cfg.transport in ("streamable_http", "sse"):
    if not cfg.url:
        raise ValueError(f"MCP server {name!r} with {cfg.transport} transport requires 'url'.")
```

本地的没写命令，网上的没写网址，都会当场指出来，而且说清楚是哪一个服务、缺了什么。报错的时候，把名字带上，用户才知道该去改哪里。

## 八、跟着一个新技能走一遍

我们来走一遍。你说：把刚才的发布流程，整理成一个技能。

模型调用技能工具，起名叫 release-checklist，意思是发布清单，再附上正文。技能管理器检查名字，检查格式，扫描内容，都没问题，写进磁盘。它回复说：已经建好，这个会话里可以用斜杠点名，下个会话会自动出现在目录里。

你接着输入：`/release-checklist 发布 1.2.0`。

命令解析器认出这是一个技能的名字，把它放进点名名单，再把后半句话当作普通的消息发出去。技能中间件看到点名，目录里没有，就去磁盘上找，找到后把正文插进对话。模型读到了完整的流程，一步步照做。

```text
luban> /release-checklist 发布 1.2.0
本轮已 Pin 注入技能 'release-checklist'。
收到，先跑测试，再改版本号，最后写更新日志。
```

明天，你开了一个新会话，只说一句：发布新版本。目录里已经有它了，模型看到简介，觉得正合适，自己就去把正文读了出来。

以后想改东西：想改技能的格式或检查规则，去技能管理器；想改点名的方式，去技能中间件；想接外部工具，改配置就行，不用动代码。

## 九、怎么证明它是对的

有一个测试，把刚才的场景完整演了一遍：先创建技能，再点名使用，最后开一个新会话。

```python
# tests/integration/test_agent_e2e.py（节选）
# test_e2e_skill_create_cache_invariance_and_same_session_pin
assert sys_prompts_t1[0] == sys_prompts_t1[-1] == turn2_call[0].content
assert "fresh-skill" not in str(sys_prompts_t1[0])
assert any(
    "fresh-skill" in str(m.content) and "Step A: run pytest on the module." in str(m.content)
    for m in turn2_call[1:]
)
assert "fresh-skill" in str(turn3_sys_prompt)
```

第一行，整个会话的系统提示词始终没变，缓存保住了。第二行，新技能确实不在目录里。第三行，但是它的正文，出现在了对话的消息里。最后一行，到了新会话，它已经进了目录。

```bash
.venv/bin/pytest -q tests/integration/test_agent_e2e.py -k skill_create
```

## 十、它还不完美

第一个，**一个外部服务坏了，整个程序都起不来**。我试着配了一个不存在的服务，启动时直接报错退出。更合理的做法，是跳过坏的那个，提醒一声，其他照常工作。

第二个，**外部工具不经过审批**。第 3 章的审批，只管执行命令这一个工具。如果你接了一个能删数据库的外部工具，它执行之前是不会问你的。

第三个，**安装时，附录可能悄悄少几个**。图片这类不是文本的文件，会跳过；被扫描拦下的附录，也不会写入。可报告里什么都不说，照样显示安装成功。脚本的可执行权限也不会保留。

## 十一、回头看这一章

这一章有两个想法，值得带走。

一个是**渐进披露**：不要把所有东西一股脑塞给模型，先给目录，需要时再给正文。这不光适用于技能，凡是资料多、上下文有限的场合都用得上。

另一个是**新东西走消息，不动系统提示词**。这条规律，我们已经用了两次。

Luban 的本事越来越大，你也越来越敢把大任务交给它。于是有一天，你交代了一件大事，放心地去开会了。一小时后回来，发现它把同一条失败的命令，执行了四十遍。

能力越大，越需要刹车。下一章，我们来装刹车。
