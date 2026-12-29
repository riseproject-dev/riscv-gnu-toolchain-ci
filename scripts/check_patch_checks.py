import argparse
import os

from riscv_patch_scope import GCC_PROJECT, is_gcc_riscv_patch, request_page


PATCHWORK_TEST_CONTEXT = "toolchain-ci-rise-test"
PATCHWORK_FINAL_STATES = {"success", "fail", "warning"}


def parse_arguments():
    parser = argparse.ArgumentParser(description="Create Patch Files")
    parser.add_argument(
        "-start",
        "--start",
        metavar="<string>",
        type=str,
        help="Start timestamp for patches",
    )
    parser.add_argument(
        "-end",
        "--end",
        metavar="<string>",
        type=str,
        help="End timestamp for patches",
    )
    return parser.parse_args()


def make_api_request(url):
    print(url)
    response = request_page(url)
    return response.headers, response.json()


def get_patchwork_check_username():
    username = os.environ.get("PATCHWORK_CHECK_USERNAME", "").strip()
    if not username:
        raise RuntimeError(
            "PATCHWORK_CHECK_USERNAME must name the Patchwork account used by CI"
        )
    return username


def has_final_check(checks, username):
    """A final testsuite verdict can be the account's only RISE check."""
    return bool(username) and any(
        check.get("user", {}).get("username") == username
        and check.get("context") == PATCHWORK_TEST_CONTEXT
        and check.get("state") in PATCHWORK_FINAL_STATES
        for check in checks
    )


def check_patch(patch, check_username=None):
    if check_username is None:
        check_username = get_patchwork_check_username()
    checks = make_api_request(patch["checks"])[1]
    if has_final_check(checks, check_username):
        return False
    # Older runs could finish before testing if the patch did not apply.
    return not any(
        check.get("user", {}).get("username") == check_username
        and check.get("context") in ("apply-patch", "toolchain-ci-rise-apply-patch")
        and check.get("state") == "fail"
        and check.get("description") == "Patch failed to apply"
        for check in checks
    )


def get_patches(start: str, end: str):
    check_username = get_patchwork_check_username()
    page_num = 1
    patches = []
    while True:
        url = f"https://patchwork.sourceware.org/api/1.3/patches/?order=date&project={GCC_PROJECT}&since={start}&before={end}&page={page_num}"
        headers, page = make_api_request(url)
        patches += page
        if 'rel="next"' not in headers.get("Link", ""):
            break
        page_num += 1

    print([patch["id"] for patch in patches])

    to_run = [
        str(patch["id"])
        for patch in patches
        if is_gcc_riscv_patch(patch) and check_patch(patch, check_username)
    ]
    print(to_run)
    if to_run:
        with open("patch_numbers_to_run.txt", "w") as f:
            nums = " ".join(to_run)
            f.write(nums)


def main():
    args = parse_arguments()
    get_patches(args.start, args.end)


if __name__ == "__main__":
    main()
