// Runs in the signed-in Amazon Content Library tab and downloads metadata locally.
(async () => {
  const storeHost = /^www\.amazon\.(com|co\.uk|co\.jp|de|fr|it|es|in|ca|com\.au|com\.br|com\.mx|nl)$/
  if (location.protocol !== 'https:' || !storeHost.test(location.hostname) ||
      !location.pathname.startsWith('/hz/mycd/')) {
    throw new Error('请在亚马逊内容库登录后，再点击这个书签。')
  }

  const csrfToken = window.csrfToken || window.mycdConfig?.csrfToken ||
    document.querySelector('input[name="csrfToken"]')?.value ||
    [...document.scripts].map(script => script.textContent.match(/\bcsrfToken\s*=\s*["']([^"']+)["']/)?.[1]).find(Boolean)
  if (!csrfToken) throw new Error('未读到内容库的会话校验值。请确认内容库已登录并加载完成。')

  async function request(path, params) {
    const body = new URLSearchParams({ clientId: 'MYCD_WebService', csrfToken, ...params })
    const result = await fetch(path, { method: 'POST', credentials: 'same-origin', redirect: 'error', body })
    if (!result.ok) throw new Error(`亚马逊内容库返回 ${result.status}。`)
    try {
      return await result.json()
    } catch {
      throw new Error('亚马逊内容库没有返回书目数据。请重新登录。')
    }
  }

  function tagsFor(item) {
    const arrays = [item.collections, item.collectionNames, item.collectionIds].filter(Array.isArray)
    if (!arrays.length) return null
    return [...new Set(arrays.flat().map(tag => {
      if (typeof tag === 'string' || typeof tag === 'number') return String(tag)
      return [tag?.name, tag?.collectionName, tag?.collectionId].find(value => typeof value === 'string') || '已有标签'
    }))]
  }

  async function ownership(contentType, category, surfaceType) {
    const items = []
    const visited = new Set()
    const batchSize = 50
    let startIndex = 0
    for (;;) {
      const answer = await request('/hz/mycd/digital-console/ajax', {
        activity: 'GetContentOwnershipData',
        activityInput: JSON.stringify({
          contentType, contentCategoryReference: category, itemStatusList: ['Active'], surfaceType,
          fetchCriteria: { sortOrder: 'DESCENDING', sortIndex: 'DATE', startIndex, batchSize, totalContentCount: -1 }
        })
      })
      const page = answer.GetContentOwnershipData
      const rows = page?.items
      if (!Array.isArray(rows)) throw new Error('书目接口缺少分页数据。')
      const total = page.numberOfItems
      if (!rows.length) {
        if (Number.isInteger(total) && startIndex < total) throw new Error('书目接口漏掉了一页。')
        break
      }
      const key = JSON.stringify(rows.map(row => row?.asin || row?.title || row?.displayTitle))
      if (visited.has(key)) throw new Error('书目接口返回了重复的分页。')
      visited.add(key)
      for (const row of rows) {
        const asin = typeof row?.asin === 'string' ? row.asin.trim() : ''
        const title = row?.title ?? row?.displayTitle
        if (asin) items.push({ asin, title: typeof title === 'string' ? title : '', collections: tagsFor(row), kind: contentType })
      }
      startIndex += rows.length
      if (Number.isInteger(total) && total >= 0 ? startIndex >= total : rows.length < batchSize) break
      await new Promise(resolve => setTimeout(resolve, 180))
    }
    return items
  }

  const types = [['KindlePDoc', 'pdocs', 'Desktop'], ['Ebook', 'booksAll', 'LargeDesktop']]
  const results = await Promise.allSettled(types.map(args => ownership(...args)))
  const failed = results.flatMap((result, index) => result.status === 'rejected' ? [types[index][0]] : [])
  if (failed.length === types.length) throw new Error('书目读取失败。请回到内容库重新登录后再试。')
  const items = results.flatMap(result => result.status === 'fulfilled' ? result.value : [])
  const snapshot = { site: location.hostname, captured_at: new Date().toISOString(), failed, items }
  const url = URL.createObjectURL(new Blob([JSON.stringify(snapshot, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = 'kindle-account-library.json'
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
})().catch(error => alert(error.message));
