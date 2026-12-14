# 第 4 章　关掉再开，接着聊

## 一、三个很自然的要求

早上你和 Luban 聊了一个多小时，一起定位了一个很难的缺陷。中午关机吃饭。

下午回来，你提了三个要求。

第一个：**接着上午的聊。** 不要让我从头解释一遍。

聊了几句，你发现它走错了方向，于是有了第二个：**撤回刚才那一步**，换个问法重来。

又过了一个月，你遇到一个相似的缺陷，隐约记得当时解决过，于是有了第三个：**帮我找找，上次是怎么解决的？**

这三个要求，听起来都是“把对话存下来”。那么，存一份就够了吗？

## 二、同一段对话，两种用法

我们来看看，这三个要求各自需要存什么。

要接着聊，就得恢复到和关机之前一模一样的状态。不光是说过的话，还有调用过的工具、工具的结果、冻结的提示词、各种计数，一样都不能少。而且要撤销的话，光存最新的状态还不够，每走一步都得留一份。

要搜索历史，需求就反过来了。你只想看人说的话和它的回答。那些工具输出，动不动就是几千行代码，存进来只会干扰搜索。你需要的是能快速按关键词查找，还能按会话列出来。

一个要**完整、精确**，给机器看。一个要**干净、好找**，给人看。

能不能用同一份数据来满足？试试看。如果在完整的状态里搜索，就会发现它是一大块打包好的数据，没法直接搜文字，何况里面全是工具输出的噪音。如果反过来，只存干净的文字，那就没法恢复到原来的状态。

所以 Luban 存了两份。

```mermaid
flowchart LR
    C["对话"] --> A[("检查点库<br/>完整、精确<br/>给机器恢复用")]
    C --> B[("归档库<br/>干净、可搜索<br/>给人查找用")]
    A --> A1["续接、撤销"]
    B --> B1["搜索、列表、统计"]
```

一份叫**检查点库**，由 LangGraph 管理，存的是完整的状态，专门用来恢复。另一份叫**归档库**，是我们自己设计的，存的是干净的对话，专门用来查找。

两份数据，意味着两个好处，也意味着一个麻烦。好处是各司其职，各自都能做到最好。麻烦是：它们必须对得上。撤销的时候，检查点退回去了，归档怎么办？压缩的时候，归档变了，检查点怎么办？这一章最难的地方，就在这里。

这里要先定一个原则：**两份对不上的时候，听谁的？** 听检查点的。它才是对话真正的样子，归档只是一份抄本。

## 三、把需求拆开

两份数据定下来，剩下的就是四个问题。

第一，**检查点怎么存？** 这个最省心，LangGraph 已经做好了，我们只要告诉它存在哪里。

第二，**归档什么时候写、写什么？** 要写得及时，又不能重复。

第三，**怎么搜得又快又准？**

第四，**怎么撤销？** 让时间倒流，听上去像魔法，怎么实现？

验收标准是：程序重启以后能接着聊；撤销之后，就像那句话从来没说过；搜索不用调用模型，不花钱；写了一半程序崩了，已经说过的话不能丢。

## 四、划分模块

先看谁会用到归档库。写入的时候，中间件要用。搜索的时候，模型的工具要用。列出历史会话，终端和网页要用。所以它是一个独立的模块，放在领域层。

谁来触发写入？每次对话都必须写，所以是中间件。

谁来触发搜索？由模型决定，所以是工具。

那么撤销呢？它是用户发起的，要操作整个会话的状态，所以归运行时管。

```mermaid
flowchart TD
    R["运行时<br/>续接、撤销"] --> CP[("检查点库")]
    R --> AR["会话归档"]
    M["归档中间件<br/>每次回复后写入"] --> AR
    T["搜索工具<br/>模型决定何时搜"] --> AR
    U["终端、网页<br/>列出历史"] --> AR
    AR --> DB[("归档库")]
```

```text
luban/
├── storage/checkpointer.py          打开检查点库
├── storage/session_archive.py       会话归档
├── storage/models.py                归档库的表结构
├── middleware/session_archive.py    归档中间件
├── tools/session_search_tool.py     搜索工具
└── runtime/_state_ops.py            撤销
```

## 五、详细设计：要写哪些类和函数

| 验收标准 | 由谁负责 | 输入 → 输出 |
|---|---|---|
| 重启后接着聊 | `open_checkpointer()` | 数据库路径 → 检查点 |
| 说过的话不丢 | `SessionArchiveMiddleware.after_model()` | 会话状态 → 状态更新 |
| 不重复写入 | `SessionArchive.append_message()` | 消息、唯一身份 → 行号 |
| 压缩后另起一段 | `SessionArchive.split_session_on_compression()` | 会话编号 → 新的一段 |
| 搜索不花钱 | `SessionArchive.search_discover()` | 关键词 → 命中列表 |
| 像没说过一样 | `undo_last_turn_on_graph()` | 会话编号 → 提示、被撤的那句话 |

```mermaid
classDiagram
    class SessionArchive {
        -_conn
        -_lock
        +create_session(session_id, thread_id)
        +append_message(session_id, role, content, message_uid)
        +split_session_on_compression(thread_id, new_session_id)
        +search_discover(query, exclude_thread_id)
        +scroll_messages(session_id, around_message_id)
        +browse_sessions(limit)
        +record_run(run_id, thread_id)
    }
    class SessionArchiveMiddleware {
        -_archive
        +after_model(state, runtime)
        +after_agent(state, runtime)
        -_archive_slice(session_id, messages, start_index)
    }
    class SessionArchiveState {
        active_archive_session_id
        archived_message_count
        last_summarization_cutoff
    }
    class DiscoveryHit {
        +anchor_messages
        +bookend_start
        +bookend_end
    }
    SessionArchiveMiddleware --> SessionArchive : 写
    SessionArchiveMiddleware ..> SessionArchiveState : 记住写到哪了
    SessionArchive ..> DiscoveryHit : 返回
```

先看这张图里的状态类。中间件要在会话状态里存东西，就得先声明有哪些字段。这里有三个：正写到哪一段，写到第几条，上次压缩切在哪里。三个字段都标成了私有，意思是，只给自己用，别的代理看不到。

### 类一：SessionArchive

它是所有读写归档库的唯一入口，别的模块不许自己写查询语句。要求：

1. 所有操作都先拿锁；写操作要么全成功，要么全撤回。
2. `append_message` 必须可以放心地重复调用：同一条消息写两次，结果和写一次一样。
3. `split_session_on_compression`：关掉旧段和开新段，必须是一个整体，不能只做一半。
4. `search_discover`：同一场对话只返回一条，关键词里有特殊符号不能报错。
5. 返回的都是只读的数据类，不把数据库的行直接交出去。

### 类二：SessionArchiveMiddleware

1. 模型每次回复后写一次，一轮结束再写一次。
2. 只写上次之后新增的。
3. 只写人和模型说的话，跳过工具输出和内部插入的消息。
4. 发现压缩过，先补写旧段，再开新段。
5. 没有变化时返回空，不要产生多余的状态更新。

### 函数：undo_last_turn_on_graph

```python
# luban/runtime/_state_ops.py
async def undo_last_turn_on_graph(graph, session_archive, thread_id) -> tuple[str, str | None]: ...
```

为什么它是一个函数，而不是运行时的一个方法？因为它只需要三样东西，图、归档、会话编号，不需要运行时的其他任何东西。把需要的东西明明白白写在参数里，就能单独测试，读的人也一眼看得出它会碰什么。

要求：

1. 找到最后一句用户真正说的话，内部插入的不算。
2. 往回翻快照，找到第一份不含这句话的。
3. 一样都没找到，友好地告诉用户，不报错。
4. 恢复消息时，要先清空，再放回。
5. 登记过的状态，一起恢复。
6. 归档写到哪一段，听归档库的，不恢复。
7. 写回之后，不能留下没做完的步骤。
8. 返回被撤掉的那句话，因为“重试”还要用它。

八条要求，对应到后面“时间怎么倒流”和“三个坑”两小节。读的时候可以一条条对。

## 六、逐个模块，从设计到实现

### 检查点：一个会话一个编号

检查点的事情，框架全包了，我们只要打开一个数据库：

```python
# luban/storage/checkpointer.py（简化）
@asynccontextmanager
async def open_checkpointer(db_path):
    async with AsyncSqliteSaver.from_conn_string(str(db_path)) as saver:
        await saver.setup()
        yield saver
```

打开之后，在装配的时候把它交给 Agent，之后每走一步，框架都会自动存一份快照。

怎么区分不同的会话？靠一个编号，叫线程编号。每次跑对话的时候带上它，框架就知道该去取哪个会话的状态。续接会话，说到底就是用同一个编号再跑一次。换一个编号，就是全新的会话。

就这么简单，第一个要求已经满足了。

### 会话归档：设计几张表

归档库要自己设计。先想清楚要存什么，这决定了要有几张表。

要能列出历史会话，所以要有一张**会话表**，记着标题、模型、工作目录、什么时候开始的。

要能看到说过的话，所以要有一张**消息表**，一行一句话。

要能快速搜索，所以给消息表配一个**全文索引**。SQLite 自带这个功能，叫 FTS5，不用装任何别的东西。

还要知道每一轮花了多少时间、为什么结束，所以还有一张**运行记录表**。

```mermaid
erDiagram
    SESSIONS ||--o{ MESSAGES : "包含"
    SESSIONS |o--o| SESSIONS : "压缩后接续"
    MESSAGES ||--|| FTS : "自动同步"
    SESSIONS ||--o{ RUNS : "每轮一条"
```

全文索引有个问题：它和消息表是分开的，怎么保证两边一致？如果每次写消息的时候，都要记得再写一次索引，迟早会有人忘。所以交给数据库自己做，用触发器：

```sql
-- luban/storage/models.py，SCHEMA_SQL（节选）
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;
```

消息表一旦插入一行，索引就自动跟着插入一行。写代码的人根本不用知道有索引这回事，也就不会忘。

注意到图里有一根线，从会话表指回了它自己吗？这是为了应对压缩。对话太长的时候会被压缩成摘要，这个在第 8 章会讲。压缩之后，归档里就另起一段，同时记下它的前一段是谁。所以一场完整的对话，可能由好几段首尾相连。

### 几个人同时来写，怎么办

归档库只有一个文件，可是要用它的人不少。网页版里，几个会话可能同时在跑，都要往里写；这边在写，那边可能正在搜。

SQLite 能应付吗？能，但有几处要自己安排好。

先说连接。SQLite 默认规定，哪个线程打开的连接，就只能由哪个线程用。而 Luban 的工具可能在别的线程里执行。所以要把这条限制关掉。关掉以后，就得自己保证不会两个人同时用，于是加了一把锁，每个操作都先拿锁。

再说等待。终端和网页可能同时开着，是两个不同的程序，锁管不到对方。这时候就要靠数据库自己：打开一种叫预写日志的模式，读和写就不会互相挡路；再设一个等待时间，碰上对方正在写，先等五秒，而不是立刻报错。

```python
# luban/storage/session_archive.py（节选）
self._lock = threading.RLock()
self._conn = sqlite3.connect(raw_path, check_same_thread=False, isolation_level="IMMEDIATE")
...
self._conn.execute("PRAGMA journal_mode=WAL")
self._conn.execute("PRAGMA busy_timeout=5000")
```

请看那把锁，它叫可重入锁，意思是同一个人可以拿好几次。为什么需要？因为有的操作里面会调用另一个操作。比如压缩时切分会话，第一步就要查当前会话，而查询自己也要拿锁。如果是普通的锁，它就会自己等自己，永远等不到。

### 归档中间件：一次一点，不重不漏

接下来是写入。选哪个时机？

最容易想到的，是等一轮结束了再写。但一轮可能要跑半个小时，中途程序崩了，这半个小时的内容就全丢了。所以要更勤快一些：模型每回复一次，就写一次。一轮结束的时候，再写最后一次。

可写得这么勤，怎么保证不重复？每次拿到的，都是从头到尾的完整对话。

这里用了两道保险。第一道，在会话状态里记一个数：上次已经写到第几条了。这次就从那里往后写：

```python
# luban/middleware/session_archive.py，after_agent（节选）
prior_count = int(state.get("archived_message_count") or 0)
start_idx = min(max(0, prior_count), len(messages))
...
if start_idx < len(messages):
    self._archive_slice(session_id, messages[start_idx:], start_idx)
...
update = {
    "active_archive_session_id": session_id,
    "archived_message_count": len(messages),
}
```

第二道，给每条消息一个唯一的身份。写入的时候先查一查，有了就不再写。这样即使第一道出了差错，数据库里也不会有两条一样的。

先查后写，代码是这样：

```python
# luban/storage/session_archive.py，append_message（节选）
with self._lock, self._conn:                              # ① 拿锁，并开启事务
    if message_uid is not None:
        existing = self._conn.execute(
            "SELECT id FROM messages WHERE session_id = ? AND message_uid = ?",
            (session_id, message_uid),
        ).fetchone()
        if existing is not None:
            return int(existing["id"])                    # ② 已经有了，返回原来的
    cursor = self._conn.execute("INSERT INTO messages ...", ...)
    return int(cursor.lastrowid)
```

这种“做一次和做十次结果一样”的性质，叫**幂等**。有了它，上面的人就可以大胆地重试，而不用小心翼翼地记着自己做没做过。

那么消息的唯一身份从哪里来？消息自己有编号，就用编号；没有，就用“第几条，谁说的，内容的指纹”拼一个出来。

为什么要两道？因为第一道保证快，不用每次都从头检查；第二道保证对，哪怕计数乱了也不怕。快的那道可以出错，因为有慢的那道兜底。

至于写什么，前面说过，只要人说的话和它的回答。工具的输出不要，内部插入的提醒也不要。这样搜索起来才干净。

这里有个问题：内部插入的提醒，在框架眼里也是一条“用户消息”，长得一模一样，怎么认出来？办法是插入的时候，给它盖一个章，写明来源；归档的时候，看到这几种章，就跳过：

```python
# luban/middleware/session_archive.py（节选）
_IGNORED_LC_SOURCES = frozenset({"learning_nudge", "pinned_skill"})
...
lc_source = msg.additional_kwargs.get("lc_source")
if lc_source in _IGNORED_LC_SOURCES:
    continue
```

以后你写的中间件，如果也要往对话里插一条消息，记得盖章，再把章的名字登记到这里。忘了的话，用户翻聊天记录时，就会看到一句自己从没说过的话。

### 压缩的时候，这一刀切在哪

前面说过，对话压缩以后，归档要另起一段。听起来只是新建一行，但请想一个问题：这一刀，应该切在哪里？

来看一个具体的例子。会话里一共有十条消息，归档已经写到第六条。这时压缩发生了，前八条被压成了摘要。

最简单的写法，是看到压缩就另起一段，然后把没写的第七到第十条，全写到新的那段里。错在哪里？第七、第八条，明明是压缩之前的内容，却被算到了压缩之后。以后去搜索，这两条的上下文就全错了。

所以要分两步：先把切口之前、还没写的，补写到旧的那段；再开新段，写剩下的：

```python
# luban/middleware/session_archive.py，after_agent（节选）
if new_cutoff is not None and new_cutoff != last_cutoff:
    split_idx = min(max(start_idx, new_cutoff), len(messages))
    if split_idx > start_idx:
        self._archive_slice(session_id, messages[start_idx:split_idx], start_idx)
        start_idx = split_idx
    new_session_id = uuid.uuid4().hex
    self._archive.split_session_on_compression(thread_id, new_session_id, model=...)
    session_id = new_session_id
```

还有一个细节：它怎么知道“刚刚发生过压缩”？压缩是另一个中间件做的，归档中间件并不知情。

它的办法是对比。压缩之后，会话状态里会留下一个切口的位置。归档中间件每次都看一眼，和自己上次记下的比一比，不一样，就说明又压缩过一次。

两个中间件谁也不认识谁，只通过会话状态里的一个数字，就配合上了。这是中间件之间合作的标准姿势：**不要互相调用，通过状态来交流。**

### 搜索工具：一个工具，三种用法

现在让模型能搜索历史。想一想，人翻聊天记录是怎么翻的？

先看看最近聊过什么。想起一个关键词，就搜一下。搜到一条，再往前后翻翻，看看上下文。

所以搜索工具就提供了这三种用法，根据参数自动判断：什么都不给，列出最近的会话；给关键词，就搜索；给出一条消息的位置，就看它的前后文。

搜索的结果也有讲究。只返回命中的那一句，模型往往看不懂来龙去脉。所以每个结果都带三样东西：命中的那句话和前后几句，这场对话的开头几句，还有结尾几句。开头说明当时要解决什么问题，结尾说明最后怎么样了。有头，有尾，有现场， 不用把整段对话都读一遍，就能明白个大概。

整个过程没有调用模型，全是数据库查询，又快又不花钱。

### 从关键词到结果，中间走了四步

搜索看起来就是一条查询语句，可直接把用户的关键词丢进去，会遇到不少麻烦。我们一步步看。

**第一步，清洗关键词。** 全文搜索有自己的一套语法，引号、星号、括号都有特殊的含义。模型如果搜一段代码，里面带着这些符号，查询就会直接报错。所以要先把它拆成一个个干净的词。

**第二步，多捞一些。** 用户想要五条结果，是不是查五条就够了？不够。因为后面还要去重，去完可能就只剩一条了。所以先捞上来三百条，再慢慢挑。

**第三步，同一场对话只留一条。** 一个词在一场对话里可能出现几十次。如果不管，五条结果全来自同一场对话，等于只有一条。

而且还记得吗，一场长对话，可能被压缩切成好几段，在数据库里看起来像是好几场。所以不能只看会话编号，要顺着“前一段是谁”，一路找到最开头的那一段。开头相同的，就算同一场：

```python
# luban/storage/session_archive.py，search_discover（节选）
root_id = resolve_lineage_root(session_id, parent_map)
if root_id in seen_roots:
    continue
seen_roots.add(root_id)
```

**第四步，补上头尾。** 把命中的那句话前后几句、整段的开头和结尾都取出来，拼成一份完整的结果。取头尾的时候，要跳过压缩产生的摘要，因为那是机器写的，不是当时真正说的话。

另外，默认会排除当前这个会话。为什么？因为当前说的话，模型本来就看得见，搜出来毫无意义，反而会占掉名额。

### 撤销：时间怎么倒流

最后，也是最有意思的部分：撤销。

因为每走一步都存了快照，所以撤销其实就是：找到用户说那句话之前的最后一份快照，恢复成它的样子。

```mermaid
flowchart LR
    S1["快照 1<br/>第一轮结束"] --> S2["快照 2<br/>用户：改成红色"] --> S3["快照 3<br/>改好了"]
    S3 -. 撤销：恢复成快照 1 的样子 .-> S4["快照 4<br/>内容同快照 1"]
```

怎么找？从最新的快照往回翻，翻到第一份不包含那句话的，就是它：

```python
# luban/runtime/_state_ops.py，undo_last_turn_on_graph（节选）
async for snapshot in graph.aget_state_history(config):
    snap_values = snapshot.values if isinstance(snapshot.values, Mapping) else {}
    snap_msgs = list(snap_values.get("messages") or [])
    if target_msg.id is not None:
        if all(m.id != target_msg.id for m in snap_msgs):
            prior_snapshot = snapshot
            break
```

找到之后，请注意，我们并没有把后面的快照删掉，而是在最后追加一份新的，内容和旧的一样。历史只增不改，这样更安全。

恢复哪些内容？对话当然要恢复。但还有许多别的状态：归档写到了第几条，还有下一章会讲到的冻结的提示词、学习提醒的计数。如果只恢复对话，忘了恢复计数，归档中间件就会以为自己已经写过了，接下来新说的话就会漏掉。

所以需要一份清单，列出所有要一起恢复的状态：

```python
# luban/runtime/_state_ops.py（节选）
_RESTORABLE_CHANNELS = (
    ("_summarization_event", None),
    ("archived_message_count", 0),
    ("turns_since_learning", 0),
    ("frozen_context", None),
    ("frozen_memory_block", None),
    ...
)
```

如果你以后写了一个新的中间件，在会话状态里存了东西，而它应该跟着撤销一起回退，记得来这里登记一下。这是整个项目里最容易忘记的一处。

### 写回去的时候，有三个坑

找到了旧的快照，再把它写回去，听起来是最简单的一步。其实这里有三个坑，一个比一个隐蔽。

第一个坑，消息只会增加，不会减少。

把旧的消息列表写回去，你会发现，什么都没有变。为什么？因为在 LangGraph 里，消息这个字段的更新规则是合并，不是替换。你写回去旧的三条，它一看，这三条我都有，那就什么也不用做，后来的那些还在。

所以得先下一道命令，把所有的消息清掉，再把旧的放进去：

```python
# luban/runtime/_state_ops.py，undo_last_turn_on_graph（节选）
restore_update: dict[str, Any] = {
    "messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), *prior_messages],
    "pinned_skills": Overwrite(list(prior_values.get("pinned_skills") or [])),
}
```

第二行的点名技能也是同样的道理，它也有合并的规则，所以要明确说：这是覆盖。

第二个坑，写完之后，它以为自己还没做完。

假设撤销的时候，Agent 正停在一条危险命令上等审批。状态恢复了，消息也对了，可是图里还记着：下一步该执行那条命令。用户再说一句话，它可能就接着去执行了。

所以写回去的时候，还要告诉框架：这份状态，请当作最后一个环节刚刚写完的。既然最后一个环节都完成了，后面自然没有事要做了：

```python
# luban/runtime/_state_ops.py，undo_last_turn_on_graph（节选）
terminal_node = _resolve_terminal_node(graph)
if terminal_node is not None:
    await graph.aupdate_state(config, restore_update, as_node=terminal_node)
```

第三个坑，有一样东西，偏偏不能恢复。

恢复状态的时候，最顺手的写法是把所有东西都换成旧的。可是“现在正写到归档的哪一段”，不能换。

想想看，如果在这期间发生过一次压缩，旧的那一段在归档库里已经被标记为结束了。要是跟着恢复成旧的，接下来说的话，就会写进一个已经关门的段落里。

所以这一项要反过来，去归档库里问：现在开着的是哪一段？以它为准。

你看，“恢复到过去”，并不是简单地把一切都倒回去。有的东西属于这段对话，要跟着倒；有的东西属于外面的世界，倒不回去。分清楚这两类，是做撤销功能最关键的一步。后面“还不完美”里要说的，文件不会跟着撤销，其实也是同一个道理。

### 撤销之后，再来一次

有时候用户并不想换个问法，只想让它重新答一遍，这就是 `/retry`。

听起来就是：先撤销，再把原来那句话发一遍。可是有一种情况要小心：如果用户刚刚已经撤销过，再输入 `/retry` 呢？照着“先撤销”来，就会多撤掉一轮，把更早的一轮对话也弄没了。

所以撤销的时候，要顺手把撤掉的那句话记下来。`/retry` 先看看有没有记着：有，说明刚撤过，直接重发；没有，才去撤销。等用户说了新的话，记着的那句就作废。

### 列出来的，应该是“一场”，不是“一段”

接着聊的时候，用户可以用 `/resume` 看到最近的会话，挑一个回去。

直接把会话表列出来行不行？前面说过，一场长对话会被压缩切成好几段。直接列，同一场就会出现好几次，用户看着一串差不多的名字，不知道该选哪个。所以列之前，要按线程编号合并，同一场只留最新的一段。

有一个细节：去重会让条数变少。想给用户看十条，从数据库里只取十条，合并完可能就剩三条了。所以先多取几倍，合并完，再截到十条。

### 改名、收起和删除

会话多了，还得能整理。网页的会话列表里，就有三个动作：改名、收起、删除。收起在界面上写的是“归档对话”，这里换个说法，免得和归档库混在一起。

难点又是那一个：你看到的是一场，库里存的却可能是好几段。

改名，`rename_thread` 把每一段的标题都改掉。只改最新的一段，以后搜索命中了前面的段落，看到的还是旧名字。

收起，`set_thread_archived` 给每一段打上“已收起”的记号，内容一个字不删。想放回来的时候，只重新打开最新的那一段，因为接下来的话只会写到那里，前面的段落早就结束了。

删除，`delete_thread` 把这一场的所有段落、消息、运行记录一起删掉。消息不用自己动手，数据库里写好了规则：会话没了，它的消息跟着走。只是动手之前，要先把别处“前一段是谁”的指向清空，不然数据库会拦住，不让删一条还被别人指着的记录。

## 七、跟着三个要求走一遍

回到开头的三个要求。

**接着聊。** 用户在命令行加上继续的选项，终端去归档库查最近的一场对话，拿到线程编号，用这个编号跑下一轮。框架从检查点库里取出完整的状态，一切就像没有离开过。你看，两份数据在这里打了个配合：归档库负责找到是哪一场，检查点库负责恢复成原样。

**撤回。** 用户输入撤销命令，运行时往回翻快照，找到那句话之前的状态，连同各种计数一起恢复，追加一份新的快照。

**找历史。** 用户问上次怎么解决的，模型觉得该查一查，就调用搜索工具，去归档库里搜关键词，拿到有头有尾的片段，告诉用户答案。

撤回，在终端里是这样的：

```text
luban> 把按钮改成红色
好，按钮改成红色了。
luban> /undo
已回退上一轮对话：把按钮改成红色
luban> 把按钮改成蓝色
好，按钮改成蓝色了。
luban> /exit
Goodbye. Resume with: luban -c  or  luban --resume thread-ch4
```

最后一行，是它临走前告诉你，下次怎么接着聊。

以后想改东西：想多存一些信息，去看归档库的表结构；想改写入的内容，去归档中间件；想改搜索的结果，去会话归档；想改撤销的范围，去那份清单。

## 八、怎么证明它是对的

续接最直接的检验，是把数据库关掉再打开，看状态还在不在。撤销和搜索，也各有一个完整的测试：

```bash
.venv/bin/pytest -q tests/unit/test_storage.py -k persists_across_reopen
.venv/bin/pytest -q tests/integration/test_runtime.py -k undo_retry
.venv/bin/pytest -q tests/integration/test_agent_e2e.py -k archive_recall
```

看看搜索的那个，它演的就是“一个月后”的场景：

```python
# tests/integration/test_agent_e2e.py，test_e2e_session_archive_recall（节选）
await bundle.graph.ainvoke(
    {"messages": [HumanMessage(content="Investigate quantum-pickle")]},
    config={"configurable": {"thread_id": "s1"}},
)
s2_res = await bundle.graph.ainvoke(
    {"messages": [HumanMessage(content="What did we learn about quantum-pickle?")]},
    config={"configurable": {"thread_id": "s2"}},
)
...
assert "quantum-pickle" in search_tool_result
```

在第一个会话里研究一个生僻的词，然后打开第二个全新的会话来问。两个会话的线程编号不同，状态完全隔离，能找到，就只可能是从归档库里搜出来的。

## 九、它还不完美

第一个，**中文搜索很容易搜不到**。这是我实测出来的。SQLite 默认的分词，靠空格和标点来断词，可是中文的词之间没有空格，一整句话会被当成一个词。归档里有“写测试”，去搜“测试”，结果是零。对中文用户来说，这是眼下最该修的一个问题。

第二个，**撤销只撤销对话，不撤销文件**。它让 Luban 忘掉了上一步，但上一步改过的文件不会变回去。你撤销以后，它以为什么都没做过，可代码已经改了。

第三个，**删除只删了一半**。它只清了归档库，没有清检查点库。我试过，删掉一个会话，再用同一个编号说话，模型仍然看得到删掉的内容，接着还会报一个数据库错误，因为检查点记着的那一段，归档里已经没有了。两份数据要一起改，这里正好漏了一份。

## 十、回头看这一章

这一章的核心，是一个听起来有点浪费的决定：同一份对话，存两遍。

数据怎么存，取决于怎么用。当同一份数据有两种截然不同的用法时，与其勉强凑合，不如各存一份，再说清楚以谁为准。这样的思路，在许多系统里都能见到。

到这里，Luban 能聊、能干、知道分寸，关机再开也能接着来。它已经是一个靠谱的工具了。

但你总觉得和它之间还隔着一层。你昨天告诉过它项目用 pytest，今天开了一个新会话，它又忘了。

能接着聊，不等于记得住。下一章，我们让它真正地认识你。
