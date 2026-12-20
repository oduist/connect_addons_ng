# Reading the Documentation

**Connect Book** puts this documentation inside Odoo. Every Connect module
keeps its pages next to its own code, and the Book collects the pages of the
modules that are actually installed on your database — so what you read always
matches what you run. There is nothing to install separately and nothing to
keep in sync by hand.

## Opening a book

Everything sits under the **Connect** top menu, in the **Documentation**
section. The whole **Connect** menu is reserved for people who have a Connect
role, so if you cannot see it at all, ask your administrator to give you one.

- **Connect ▸ Documentation ▸ User Guide** — the everyday guides, for everyone
  who can open Connect. The page you are reading now is one of them.
- **Connect ▸ Documentation ▸ Admin Guide** — setup and configuration, for
  Connect administrators only. The menu is hidden if you are not one.

## Finding your way around

The window has two panes.

On the left is the table of contents: the installed modules in order, each with
its own pages underneath. The first page is opened for you when the window
loads. Click any other line to switch to it.

On the right is the page itself.

On a phone, use **Contents** to open the list. Choosing a result gives
the whole width back to the page.

## Find a feature

Type the name of a button or a phrase in the search box. Matching module
names keep their whole list. Matching page titles open from the top.
From two characters onward the reader also looks inside other pages and
shows the first match in each section. Matches in headings come before
mentions in paragraphs. Case and extra spaces do not matter.

Click an excerpt to jump to the highlighted passage. Press **Enter** for
the first result or **Esc** to clear the search. Use your browser's find
command to step through every occurrence on a single page.

Search covers the guide you have open. Administrators looking for setup
instructions should open the **Admin Guide**.

## Following a cross-reference

Pages link to each other — "see
[How the Book Finds Documentation](../admin/book-setup.md)" and the like. Clicking such a link inside the Book jumps straight to that page in the
right-hand pane; it does not open a new browser tab and does not lose your
place in Odoo.

A link that points at a page you are not allowed to read — an administrator
page, when you have no Connect admin role — simply does nothing.

Links that go outside the documentation (to oduist.com, to a provider's
console) open in a new tab as usual.

## Why a page may be missing

The Book only shows what is on your database:

- a module that is **not installed** contributes no pages at all;
- a module that ships **no documentation** does not appear in the list;
- the **Admin Guide** menu is invisible unless you are a Connect administrator.

If a page you expected is not there, that is what to check first — with your
administrator if need be.

## Language

The Book is served in your Odoo language when a translation of a page exists,
and in the original English otherwise. The choice is per page, so a partially
translated module shows the translated pages translated and the rest in
English. Nothing to switch on: change your own language in Odoo and reopen the
Book.
