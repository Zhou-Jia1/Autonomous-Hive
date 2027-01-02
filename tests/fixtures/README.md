# Test data for historical compatibility

The N5 fixture contains only the 97 original source inputs listed under `hive/`
and their original release inventory. It is used by the supplier migration
tests in a separate process and is not part of the installed package. The
inventory also names other historical files which are not required by the tests.
The adapter verifies the pinned inventory and every included source file.
No database, account, vault, executable distribution or environment is included.
