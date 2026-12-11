from playwright.sync_api import Page


def test_solara_basics(page: Page):
    page.goto("http://localhost:8765/", wait_until="commit")
    page.locator('text=Load Local File').wait_for(timeout=60_000)

    page.locator(".v-input", has_text="Source").click()

    print("Dropdown clicked successfully.")

    dropdown_menu = page.get_by_role("listbox")
    dropdown_menu.wait_for(state="visible")

    target_option = dropdown_menu.get_by_role("option", name="url")

    target_option.wait_for(state="visible")
    target_option.click()

    print('Selected URL')

    source = page.get_by_label("URL")
    source.wait_for()
    source.click()
    source.fill("mast:ROMAN/product/r01061_p_v01001001003001_054m53x61y62_f213_coadd.asdf")

    page.get_by_text("Align by", exact=True)

    print('Image loaded')

    import_table = page.get_by_role("button", name="Import")
    import_table.first.click()

    print('Import sucessful')

    page.locator('button').nth(4).click()
    page.locator("text=Footprints").first.click()
