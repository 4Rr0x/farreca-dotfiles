---
name: cpp98_42_school
description: Enforces strict ISO C++98 standard and 42 School subject constraints. Use when implementing, refactoring, or reviewing code in 42_webserv or any 42 School C++ project.
---

# C++98 & 42 School Engineering Discipline

## 1. Compiler Toolchain & Language Standard
All code in this repository must compile cleanly under the authoritative toolchain flags:
```sh
c++ -Wall -Wextra -Werror -std=c++98
```
Any compiler warning, diagnostic, or use of post-C++98 features is treated as a fatal failure.

## 2. Strictly Prohibited Post-C++98 Constructs
Never use or introduce features introduced in C++11, C++14, C++17, or C++20:
- **`nullptr`**: Forbidden. Use `NULL` or `0`.
- **`auto` Type Deduction**: Forbidden. Always declare explicit types (`std::string::iterator`, `size_t`, etc.).
- **Range-Based `for` Loops**: Forbidden (`for (auto x : vec)`). Use explicit iterator loops:
  ```cpp
  for (std::vector<std::string>::const_iterator it = vec.begin(); it != vec.end(); ++it)
  ```
- **Move Semantics & Rvalue References**: Forbidden (`std::move`, `&&`). Manage copies or pointer handoffs explicitly.
- **Smart Pointers**: Forbidden (`std::unique_ptr`, `std::shared_ptr`, `std::weak_ptr`). Use RAII with stack objects or Orthodox Canonical Form for dynamically allocated resources.
- **`constexpr`**: Forbidden. Use `const` variables or `enum` definitions.
- **Lambda Expressions**: Forbidden (`[capture](params) { body }`). Use regular functions or functors.
- **C++11 Headers**: Forbidden. Never `#include` `<chrono>`, `<thread>`, `<atomic>`, `<mutex>`, `<regex>`, `<array>`, `<unordered_map>`, `<unordered_set>`, `<tuple>`, `<type_traits>`, or `<initializer_list>`.
- **In-Class Member Initializers**: Forbidden (e.g., `int _fd = -1;` inside class definition). Initialize members in constructor initializer lists.
- **Delegating & Inheriting Constructors**: Forbidden.
- **Initializer Lists**: Forbidden (`std::vector<int> v = {1, 2, 3};`). Construct and `.push_back()`.
- **`static_assert`**: Forbidden.
- **Scoped Enums**: Forbidden (`enum class`). Use standard `enum`.

## 3. Authoritative Webserv Subject External Functions
Per the 42 School Webserv Subject (v24.1), only standard C++98 library functions and the following external POSIX/C functions are permitted:
- **Process & Execution**: `execve`, `fork` (ONLY permitted for CGI execution; must not execute another web server), `waitpid`, `kill`, `signal`.
- **Pipes & Duplication**: `pipe`, `dup`, `dup2`, `socketpair`.
- **Error Handling**: `strerror`, `gai_strerror`, `errno` (see Section 4 for strict errno rules).
- **Network Byte Order**: `htons`, `htonl`, `ntohs`, `ntohl`.
- **Multiplexing I/O**: `poll`, `select`, `epoll` (`epoll_create`, `epoll_ctl`, `epoll_wait`), `kqueue` (`kqueue`, `kevent`).
- **Sockets**: `socket`, `accept`, `listen`, `send`, `recv`, `shutdown`, `bind`, `connect`, `getaddrinfo`, `freeaddrinfo`, `setsockopt`, `getsockname`, `getprotobyname`.
- **File System & Descriptors**: `fcntl`, `close`, `read`, `write`, `access`, `stat`, `open`, `opendir`, `readdir`, `closedir`, `chdir`.

> [!CAUTION]
> **External & Boost Libraries Prohibited:** Any external library and Boost libraries are strictly forbidden. Standard C functions are permitted, but prefer their C++ standard library equivalents whenever possible.
> **macOS Flag Restriction:** On macOS, `fcntl()` is permitted ONLY with flags `F_SETFL`, `O_NONBLOCK`, and `FD_CLOEXEC`. Any other flag is forbidden.

## 4. Runtime Architecture & I/O Invariants
1. **Single Event Loop (`poll()`):**
   - The server must be non-blocking and use a single `poll()` (or equivalent multiplexer) for all I/O operations between clients and the server, as well as CGI pipes.
   - `poll()` must monitor both reading and writing simultaneously.
2. **Readiness-Driven I/O:**
   - You must **never** perform a `read()` or `write()` operation without first receiving a readiness notification from `poll()`.
3. **Strict `errno` Rule:**
   - **Checking the value of `errno` to adjust server behaviour is strictly forbidden after performing a `read()` or `write()` operation.**
   - Rely strictly on return values and poll event flags (`POLLIN`, `POLLOUT`, `POLLHUP`, `POLLERR`).
4. **Disk Files Exemption:**
   - Regular disk-file I/O (`open`, `read`, `write` on static files) is exempt from the `poll()` requirement.

## 5. 42 School Design & Resource Discipline
1. **Orthodox Canonical Form (OCF):**
   Every class managing dynamic resources or lifetime must implement:
   - Default constructor: `ClassName();`
   - Copy constructor: `ClassName(const ClassName &other);`
   - Copy assignment operator: `ClassName &operator=(const ClassName &other);`
   - Destructor: `virtual ~ClassName();`
2. **Resource Ownership & Leak Prevention:**
   - Every opened file descriptor (`socket`, `open`, `pipe`) must be deterministically closed on all control paths, including error exits.
   - Every `new` must have a corresponding `delete`; every `new[]` must have `delete[]`.
   - Verify with `valgrind --leak-check=full` or AddressSanitizer.
3. **Robust Error Handling:**
   - Use C++ exceptions (`std::exception`) for configuration and setup errors.
   - In the runtime request loop, translate I/O failures into appropriate HTTP error responses (e.g. 400, 404, 500) rather than terminating the process.

## 6. Build & Regression Testing Verification
Before completing any modification in `42_webserv`:
1. Compile and verify flags:
   ```sh
   make -q || make
   ```
2. Verify Makefile does not relink unnecessarily:
   ```sh
   make && make
   ```
3. Run the automated test suite:
   ```sh
   python3 tests/run.py all
   ```
