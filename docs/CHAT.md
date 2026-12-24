# Messages in the portals

Two groups of people can write to each other. Nobody else can.

| Portal | One conversation for each | Who reads and writes | Can be continued until |
| --- | --- | --- | --- |
| Internships | enrollment | the intern, the supervisor and the mentor. The coordinators can open it too. | the internship is completed or ended |
| Publishing | review assignment | that reviewer and the editors who may handle the paper | the reviewer declines or the paper is decided |

There is no conversation between two reviewers and none with an author. After the end a conversation can still be read.

Pages: `/internships/portal/messages/` and `/publishing/portal/messages/`. Each one needs the session of its own portal.

## Who gets in

The `chat` app stores messages and knows no rule about people. Each portal has one file with its rules and registers it when the site starts:

- `internships/chat_rules.py` asks `can_view_enrollment`. A replaced supervisor is out with the next click, and the new one sees everything.
- `publishing/chat_rules.py` has one function, `conversations(person)`. Pages, lists, unread numbers, emails and links all use it. It follows the role "handle a paper" and leaves out anybody who wrote the paper and every other reviewer of the paper, also a superuser or an editor-in-chief.

The answer is worked out for every request. No list of members is stored, so none can be out of date.

Somebody who may not open a conversation gets "not found", the same as for an address that does not exist. A refused visit is in the audit log, in the same words for both cases. Coordinators and superusers who open a conversation they have no part in are recorded too. They can read it and cannot write, so nobody without a part in it speaks as "Editor".

## What keeps a review blind

- The reviewer sees "Editor" and never a name. A page or an answer for the reviewer never has the name of an author.
- Beside the box the reviewer reads: "Do not write anything here that shows the authors who you are." In a double-blind journal editors are asked not to name the authors. The site cannot check what people write.
- An author does not learn that a conversation exists: not in a page, an email, the audit log or an export of personal data.
- The tables are not in the admin and not in the API.

## Messages

- Text only, up to 4,000 characters. HTML is shown as text and addresses are not links. There are no files.
- `CHAT_MESSAGES_PER_MINUTE` limits one person over all conversations. The default is 20.
- Each message has a key from the page, so a message that is sent twice is stored once.
- People can take back their own message for 15 minutes. The text is deleted and "Message removed" stays. The audit log records it without the text.
- Messages pass the same security filter as other forms. It refuses script tags, code between backticks and numbers of patients. Five refusals in 15 minutes block the address of the sender for an hour, as anywhere on the site.

## New messages and emails

An open page asks for messages after the newest one it has. It asks every 3 seconds, and up to every 20 seconds when nothing happens. It stops when the page is hidden or the person is signed out. These requests do not count as activity, so an open page does not keep somebody signed in. Without JavaScript the form works and the page shows new messages when it is loaded again.

`chat.tasks.tell_about_unread` runs every 5 minutes. It sends an email when a message was not read for 15 minutes, and at most one in an hour for each person and conversation. The email has the number of the paper or internship and a link. It has no text and no name of the writer. It needs Celery beat and a worker, like the other scheduled tasks.

## Personal data

- An export has the messages the person wrote, not the answers of others.
- Erasure deletes the text of the person's messages. The empty places stay, so that a conversation keeps its order.
- `CHAT_RETENTION_DAYS` is the age at which messages are deleted by the nightly clean-up. The default is 730, and 0 keeps them for good.

## The old messages of interns

Before, these messages were comments in the internship workspace. The migration `internships.0011_move_messages_to_chat` moves them with text, writer and time, and stops without a change if one is missing. They count as read, so nobody gets an email about them. Comments in projects and on tasks stay where they are.

## Later: without asking again and again

A connection that stays open (WebSocket) would show messages at once. It needs an ASGI server beside the present one, a Redis channel layer and a proxy rule for the new address. The rules, tables and pages here can stay as they are.
