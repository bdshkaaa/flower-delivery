const { test, expect } = require("@playwright/test");

test("Покупатель выбирает букет по поводу и бюджету", async ({ page }) => {
  await page.goto("/#/catalog");
  const initialPage = await page.evaluate(() => performance.timeOrigin);
  const names = page.getByRole("article").getByRole("heading");
  await expect(names).toHaveCount(12);

  await page.getByLabel("Повод").selectOption("birthday");
  await page.getByLabel("Цена от").fill("1700");
  await page.getByLabel("Цена до").fill("2300");
  await page.getByLabel("Сортировка").selectOption("price_desc");
  await expect(names).toHaveText(["Солнечный день", "Полевой микс"]);
  await page.getByLabel("Сортировка").selectOption("price_asc");
  await expect(names).toHaveText(["Полевой микс", "Солнечный день"]);

  await page.getByLabel("Цена от").fill("1900");
  await expect(names).toHaveText(["Солнечный день"]);
  await page.getByRole("button", { name: "Открыть: Солнечный день" }).click();
  const bouquet = page.getByRole("dialog", { name: "Солнечный день" });
  await expect(bouquet.getByText("День рождения")).toBeVisible();
  await expect(bouquet.locator(".modal-price")).toHaveText(/2\s?200\s*₽/);
  await bouquet.getByRole("button", { name: "Закрыть" }).click();

  await page.getByLabel("Цена от").fill("2250");
  await expect(page.getByText("Товары не найдены", { exact: true })).toBeVisible();
  await expect(names).toHaveCount(0);
  await page.getByRole("button", { name: "Сбросить фильтры" }).click();
  await expect(names).toHaveCount(12);
  expect(await page.evaluate(() => performance.timeOrigin)).toBe(initialPage);
});
