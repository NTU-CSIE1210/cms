# BatchDir 題型

讓選手程式在 working directory 裡自由讀寫多個檔案的題型，適合檔案 I/O 類題目。

## 設定 task

後台 task 頁面底下的 task type 選 `BatchDir`：

- **Compilation**：同 Batch，可選單獨編譯或搭配 `grader.%l`。
- **Output paths**：要評分的資料夾或檔案，逗號分隔，例如 `out` 或 `out/,log.txt`。資料夾結尾可加可不加 `/`，底下的檔案會遞迴地全部納入比對。不要填 `.`（選手的 stderr、暫存檔也會被拿去比對）。

## 準備測資

和 Batch 不同，測資的 input/output 都是 **tar.gz**（一整棵目錄樹）：
- `<name>.in.tar.gz`：執行前的 working directory。
- `<name>.out.tar.gz`：執行後 `output_paths` 底下的正確結果。例如 `output_paths` 是 `out`，archive 裡要是 `out/a.txt` 而不是 `a.txt`。

例如：

```bash
tar czf 1-03.in.tar.gz -C tests/1-03/input .
rm -rf run && cp -r tests/1-03/input run
# Run the solution inside run/
tar czf 1-03.out.tar.gz -C run out
```

全部放進一個 zip（不要有資料夾），用「Add multiple testcases」上傳，樣板填 `*.in.tar.gz`、`*.out.tar.gz`。

tar.gz 只能有一般檔案和資料夾（不能有 symlink、絕對路徑、`..`），最多 10000 個項目、總共 1 GiB，否則評測會失敗。

## 評分規則

- 只看 `output_paths` 底下的一般檔案，範圍外的檔案不影響分數。
- 檔案集合要和正解相同，內容 byte-exact 一致。全對 1.0，否則 0.0，沒有 checker。
- symlink、FIFO、讀不到的檔案都當作沒產生。
- 判錯時，學生只會看到「Output isn't correct」；後台的 submission 細節會列出少了、多了或內容不同的檔案。

選手程式可以任意讀寫檔案，但 `out/` 這類資料夾要自己 `mkdir`（除非 input 裡已有）。題目敘述裡要寫清楚輸出寫到哪裡。

## User Test

學生上傳的 input 必須是 tar.gz，所以要在 task 頁面的「Attachments」掛上範例的壓縮檔，讓學生下載後直接上傳。

下載的輸出檔名是 `output`，其實是 tar.gz，用 `tar xzf output` 解開即可。
