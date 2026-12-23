using System;
using System.IO;
using System.Security.Cryptography;
using System.Text;

namespace SpencetronChat.Services;

/// <summary>
/// Stores the user's own API key for this Windows account with DPAPI
/// (<see cref="ProtectedData.Protect"/> / <see cref="DataProtectionScope.CurrentUser"/>).
/// The key is never written in plaintext; the file can only be read back by the same user
/// on the same machine.
/// </summary>
public sealed class ApiKeyStore
{
    private static readonly byte[] NoEntropy = Array.Empty<byte>();

    private readonly string _path;

    /// <summary>Uses <c>%APPDATA%\Spencetron\key.bin</c> unless another path is given (tests).</summary>
    public ApiKeyStore(string? path = null)
    {
        _path = string.IsNullOrWhiteSpace(path) ? DefaultPath() : path;
    }

    /// <summary>Where the encrypted key lives.</summary>
    public string FilePath => _path;

    /// <summary>True when an encrypted key file exists (whether it can be decrypted is another matter).</summary>
    public bool Exists => File.Exists(_path);

    public static string DefaultPath() => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
        "Spencetron",
        "key.bin");

    /// <summary>Encrypts and writes the key. Throws <see cref="ArgumentException"/> for an empty key.</summary>
    public void Save(string apiKey)
    {
        if (string.IsNullOrWhiteSpace(apiKey))
        {
            throw new ArgumentException("The API key is empty.", nameof(apiKey));
        }

        string? directory = Path.GetDirectoryName(_path);
        if (!string.IsNullOrEmpty(directory))
        {
            Directory.CreateDirectory(directory);
        }

        byte[] plain = Encoding.UTF8.GetBytes(apiKey.Trim());
        try
        {
            byte[] cipher = ProtectedData.Protect(plain, NoEntropy, DataProtectionScope.CurrentUser);
            File.WriteAllBytes(_path, cipher);
        }
        finally
        {
            Array.Clear(plain, 0, plain.Length);
        }
    }

    /// <summary>
    /// The saved key, or <c>null</c> when there is none, it was saved by another Windows account,
    /// or the file is damaged. Never throws because of a bad file.
    /// </summary>
    public string? Load()
    {
        if (!File.Exists(_path))
        {
            return null;
        }

        byte[] plain = Array.Empty<byte>();
        try
        {
            byte[] cipher = File.ReadAllBytes(_path);
            plain = ProtectedData.Unprotect(cipher, NoEntropy, DataProtectionScope.CurrentUser);
            string key = Encoding.UTF8.GetString(plain).Trim();
            return key.Length == 0 ? null : key;
        }
        catch (CryptographicException)
        {
            return null;
        }
        catch (IOException)
        {
            return null;
        }
        catch (UnauthorizedAccessException)
        {
            return null;
        }
        finally
        {
            Array.Clear(plain, 0, plain.Length);
        }
    }

    public void Delete()
    {
        if (File.Exists(_path))
        {
            File.Delete(_path);
        }
    }
}
